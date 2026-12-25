"""ONS index-day calendar arithmetic.

Everything in this pipeline hangs off one question: *which flights would an ONS
price collector have priced, on which day?*

Per ONS FOI-2023-1164 ("Aggregate index of air fares methodology") and the ONS
CPI/RPI Technical Manual s9.5.5:

  * Collection happens on "index day", usually the 2nd or 3rd Tuesday of the
    month. The exact day is withheld in advance (ONS consider it commercially
    sensitive) and confirmed retrospectively in the following month's CPI
    bulletin, under "methodology information".
  * Prices are collected "for flights which depart on 'index day' where
    possible". So the *departure* date is itself an index day, in a future
    month -- not a rolling `today + 30` offset.
  * Advance windows by haul: domestic 1 month; short-haul/European 1 and 3
    months; long-haul 1, 3 and 6 months.
  * Return flights are included in the price: +1 week domestic, +2 weeks
    short-haul, +3 weeks long-haul.
  * The airline chosen is the one "with a departure flight closest to a
    pre-specified time on a particular day" -- i.e. a fixed target time-of-day,
    held constant month to month. Not the cheapest fare on the day.

The practical consequence, and the reason this module exists rather than a
one-line `timedelta(days=30)`: a rolling day-offset lands on a different
weekday every month, and day-of-week is one of the largest single drivers of
air fare level. Anchoring both collection and departure to Tuesdays removes a
large spurious seasonal wobble that would otherwise swamp the signal we want.
"""

from __future__ import annotations

import calendar
import dataclasses
import datetime as dt
from typing import Iterator, Literal

TUESDAY = 1  # date.weekday(): Monday == 0

HaulCategory = Literal["domestic", "european", "long_haul"]

#: Advance-purchase windows, in whole months, by haul category (ONS FOI-2023-1164).
ADVANCE_MONTHS: dict[HaulCategory, tuple[int, ...]] = {
    "domestic": (1,),
    "european": (1, 3),
    "long_haul": (1, 3, 6),
}

#: Nominal `days_out` bucket labels. These are the conventional names for the
#: 1/3/6-month windows and are what the `days_out` column stores, so that
#: grouping is stable. The *actual* elapsed days vary (a 1-month window that
#: runs 2nd-Tuesday to 2nd-Tuesday is 28 days; 3rd-to-2nd is 35) and are stored
#: separately in `days_out_actual`.
NOMINAL_DAYS_OUT: dict[int, int] = {1: 30, 3: 90, 6: 180}

#: Return-leg duration by haul category (ONS FOI-2023-1164).
RETURN_LEG: dict[HaulCategory, dt.timedelta] = {
    "domestic": dt.timedelta(weeks=1),
    "european": dt.timedelta(weeks=2),
    "long_haul": dt.timedelta(weeks=3),
}

#: ONS pick the flight departing closest to a fixed target time, the same every
#: month. The real value is not published; this is our stand-in, chosen as a
#: mid-morning departure that essentially every route in the panel operates.
#: Held constant so that month-on-month movement is not contaminated by us
#: silently switching between a 06:00 and an 18:00 flight.
DEFAULT_TARGET_DEPARTURE_TIME = dt.time(9, 0)

#: Target departure time PER HAUL, because one constant does not work.
#:
#: Four consecutive collection days (2026-08-17..20) showed the long-haul cells
#: producing 4.5-7.2% day-to-day movement while the price-blind cheapest fare on
#: the same queries moved 0.6-2.1%. The market was nearly still; the movement was
#: ours. The cause is visible in `ons_rule_time_delta_minutes`, which oscillated
#: 173 -> 273 -> 173 -> 273 and 210 -> 114 -> 114 -> 210 while the short-haul
#: cells sat perfectly flat at 59 and 66.
#:
#: Long-haul departures cluster in a bank set by arrival slots and night-flight
#: curfews -- observed 114 to 273 minutes after 09:00, so roughly 11:00-13:30.
#: NOTHING departs near 09:00. A rule that picks "closest to 09:00" among
#: candidates that are all two to four hours away is not implementing the ONS
#: rule; it is picking near-arbitrarily, and a single flight entering or leaving
#: the provider's result set relocates the choice by a hundred minutes.
#:
#: THE TENSION, STATED BECAUSE IT IS REAL: ONS do not publish their target time.
#: If theirs is 09:00 for every haul, moving ours away from it is a divergence.
#: But 09:00 was always a guess, and a guess that lands where no aircraft departs
#: is not the faithful choice -- it just makes the selection arbitrary. Two
#: things keep this reversible: `target_departure_time` is stored on every row,
#: so a mixed history is unambiguous, and `raw_response` retains every quote, so
#: any target time can be re-derived over data already collected without
#: re-querying.
TARGET_DEPARTURE_TIME_BY_HAUL: dict[str, dt.time] = {
    "domestic": dt.time(9, 0),
    "european": dt.time(9, 0),
    "long_haul": dt.time(12, 0),
}


#: Per-ROUTE overrides, because the departure bank is a property of the sector,
#: not of the haul category. This is the correction to the note above, which
#: assumed one long-haul bank existed. It does not.
#:
#: Measured 2026-09-11, mean minutes from the 12:00 target by route:
#:
#:     LHR-CPT  467      LGW-MCO   60
#:     LHR-DXB  115      LGW-JFK   20
#:     LHR-SIN   67      LHR-JFK   15
#:
#: Exclude LHR-CPT and long-haul sits 52-62 minutes off target -- BETTER than
#: domestic at 63 and close to European at 40. The 12:00 target is fine for five
#: of the six routes; the whole of the long-haul target miss is one sector.
#:
#: LHR-CPT departs 18:25 and 22:30 because it is an ~11.5-hour overnight timed to
#: land in the morning. There is no midday departure and there cannot be one, so
#: no single clock time can serve CPT, JFK (11:45) and DXB (13:40) at once. With
#: a 12:00 target its two candidates sit 385 and 630 minutes away and whichever
#: appears in the result set wins -- different aircraft, different fare buckets,
#: on the most expensive route in the panel.
#:
#: DELIBERATELY EMPTY UNTIL MEASURED. These times must come from the observed
#: candidate distribution in `raw_response`, not from the selected flight (which
#: is biased toward whatever the current target already is) and not from one
#: day's reading. `python -m ukairfares.banks` derives them; until it has run
#: against BigQuery this stays empty and every route falls back to its haul, so
#: the behaviour is unchanged rather than changed on a guess.
TARGET_DEPARTURE_TIME_BY_ROUTE: dict[str, dt.time] = {}


def target_departure_time_for(
    haul: str, override: dt.time | None = None, route: str | None = None
) -> dt.time:
    """The target time for a route, falling back to its haul.

    Precedence: explicit override, then the route's measured bank, then the
    haul default. An override still wins everywhere, so the old
    single-constant behaviour stays available for comparison -- which is what
    makes it possible to test empirically whether ONS use one time or several.

    `route` is keyword-compatible with the previous two-argument signature, so
    callers that do not know the route keep working and get haul behaviour.
    """
    if override is not None:
        return override
    if route is not None and route in TARGET_DEPARTURE_TIME_BY_ROUTE:
        return TARGET_DEPARTURE_TIME_BY_ROUTE[route]
    return TARGET_DEPARTURE_TIME_BY_HAUL.get(haul, DEFAULT_TARGET_DEPARTURE_TIME)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> dt.date:
    """Return the `n`-th `weekday` of the given month (1-based).

    >>> nth_weekday(2026, 8, TUESDAY, 2)
    datetime.date(2026, 8, 11)
    """
    if n < 1:
        raise ValueError(f"n must be >= 1, got {n}")
    first = dt.date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = 1 + offset + (n - 1) * 7
    if day > calendar.monthrange(year, month)[1]:
        raise ValueError(f"no {n}th weekday {weekday} in {year}-{month:02d}")
    return dt.date(year, month, day)


def nth_tuesday(year: int, month: int, n: int) -> dt.date:
    return nth_weekday(year, month, TUESDAY, n)


def candidate_index_days(year: int, month: int) -> tuple[dt.date, dt.date]:
    """The two plausible index days for a month: 2nd and 3rd Tuesday.

    ONS say "usually the 2nd or 3rd Tuesday". Until the bulletin confirms which,
    both are live hypotheses and we collect across a window covering both.
    """
    return nth_tuesday(year, month, 2), nth_tuesday(year, month, 3)


def index_day_ordinal(day: dt.date) -> int | None:
    """Which Tuesday-of-the-month `day` is, or None if it is not a Tuesday.

    Used to read back the ordinal from a bulletin-confirmed index day, so that
    departure targeting can reuse the same ordinal in future months.
    """
    if day.weekday() != TUESDAY:
        return None
    return (day.day - 1) // 7 + 1


def add_months(d: dt.date, months: int) -> dt.date:
    """Shift a date by whole months, clamping the day to the target month's end."""
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return dt.date(year, month, day)


def target_departure_date(
    collection_day: dt.date,
    months_ahead: int,
    ordinal: int | None = None,
) -> dt.date:
    """The departure date an ONS collector would price on `collection_day`.

    That is: the same-ordinal Tuesday of the month `months_ahead` months later.
    If `collection_day` is itself a Tuesday its ordinal is reused (so a 2nd-Tuesday
    collection targets 2nd-Tuesday departures); otherwise `ordinal` must be given.

    Falls back to the last Tuesday of the target month in the rare case that the
    requested ordinal does not exist there (e.g. a 5th Tuesday).
    """
    if ordinal is None:
        ordinal = index_day_ordinal(collection_day)
    if ordinal is None:
        raise ValueError(
            f"{collection_day} is not a Tuesday; pass an explicit `ordinal` "
            "to say which index day this collection is standing in for"
        )
    target_month = add_months(collection_day.replace(day=1), months_ahead)
    try:
        return nth_tuesday(target_month.year, target_month.month, ordinal)
    except ValueError:
        return nth_tuesday(target_month.year, target_month.month, ordinal - 1)


def return_date(departure: dt.date, haul: HaulCategory) -> dt.date:
    """Return-leg date. ONS price a return, not a one-way."""
    return departure + RETURN_LEG[haul]


@dataclasses.dataclass(frozen=True, slots=True)
class Leg:
    """One (route, advance-window) query an ONS collector would perform."""

    haul: HaulCategory
    months_ahead: int
    departure_date: dt.date
    return_date: dt.date
    #: Conventional 30/90/180 label for the window, for stable grouping.
    days_out: int
    #: Actual calendar days between collection and departure.
    days_out_actual: int
    #: Which Tuesday-of-month the departure lands on (our index-day hypothesis).
    index_day_ordinal: int


def legs_for(
    collection_day: dt.date,
    haul: HaulCategory,
    ordinal: int,
) -> Iterator[Leg]:
    """Every leg to price for one haul category on one collection day."""
    for months in ADVANCE_MONTHS[haul]:
        dep = target_departure_date(collection_day, months, ordinal=ordinal)
        yield Leg(
            haul=haul,
            months_ahead=months,
            departure_date=dep,
            return_date=return_date(dep, haul),
            days_out=NOMINAL_DAYS_OUT[months],
            days_out_actual=(dep - collection_day).days,
            index_day_ordinal=ordinal,
        )


# --- Which departure ONS will price -----------------------------------------
#
# `legs_for` copies the COLLECTION day's Tuesday-of-month onto the target month:
# a 3rd-Tuesday scrape prices the 3rd Tuesday 1/3/6 months on. ONS do not work
# that way. They collect on the index day of the collection month, for flights
# departing on the index day of the target month -- and index days do not keep
# their ordinal from month to month (15 Dec 2026 is a 3rd Tuesday, 12 Jan 2027
# a 2nd). Measured over everything collected to 30 Nov 2026, the copied ordinal
# priced ONS's exact quote for 53% of the basket, the right flight a few days
# off for 31%, and missed 17% outright.
#
# So collection now targets each month's expected ONS index day directly, from
# the same calendar the nowcast uses.

#: Index days ONS have stated in a bulletin, or that follow exactly from what
#: they stated. These are settled: no hedge is priced against them.
CONFIRMED_INDEX_DAYS: dict[tuple[int, int], dt.date] = {
    # December 2015 bulletin: data "collected on and around 15 December 2015".
    (2015, 12): dt.date(2015, 12, 15),
    # December 2020 bulletin: "Index date for December: 15 December 2020".
    (2020, 12): dt.date(2020, 12, 15),
    # November 2022 bulletin: "Index date for November: 8 November 2022" -- the
    # 2nd Tuesday kept although it fell on the 8th.
    (2022, 11): dt.date(2022, 11, 8),
    # December 2022 bulletin: "Index date for December: 13 December 2022".
    (2022, 12): dt.date(2022, 12, 13),
    # ONS, December 2025 release: in December 2024 "the return date for the
    # European flights ... was Christmas Eve" -> departed 10 December.
    (2024, 12): dt.date(2024, 12, 10),
    # Same release, and the December 2025 bulletin: "collected on or around
    # 9 December 2025".
    (2025, 12): dt.date(2025, 12, 9),
    # July 2026 bulletin: "collected on or around 14 July 2026".
    (2026, 7): dt.date(2026, 7, 14),
    # September 2026 bulletin (reconcile run of 21 October 2026): "collected on
    # or around 15 September 2026" -- the 2nd Tuesday was the 8th.
    (2026, 9): dt.date(2026, 9, 15),
    # October 2026 bulletin (reconcile run of 18 November 2026): "13 October 2026".
    (2026, 10): dt.date(2026, 10, 13),
    # November 2026 bulletin (16 December 2026): "The traditionally sourced data
    # used in this release were collected on or around 10 November 2026."
    (2026, 11): dt.date(2026, 11, 10),
}

#: CPI release dates by data month. Future entries are ONS's announced, confirmed
#: dates; past ones are here so a test can check the 36-day link against stated
#: index days. Add each new month as ONS schedule it.
RELEASE_DATES: dict[tuple[int, int], dt.date] = {
    (2020, 12): dt.date(2021, 1, 20),
    (2022, 11): dt.date(2022, 12, 14),
    (2022, 12): dt.date(2023, 1, 18),
    (2024, 12): dt.date(2025, 1, 15),
    (2025, 12): dt.date(2026, 1, 21),   # the one 43-day gap; the stated day wins
    (2026, 9): dt.date(2026, 10, 21),
    (2026, 10): dt.date(2026, 11, 18),
    (2026, 11): dt.date(2026, 12, 16),  # ONS release calendar, confirmed
    (2026, 12): dt.date(2027, 1, 20),   # ONS release calendar, confirmed
    # GOV.UK statistics announcements, all "(confirmed)", last updated 20
    # November 2026. February and March imply 3rd Tuesdays (16th) that the
    # fallback rule would not pick, as in February and March 2026.
    (2027, 1): dt.date(2027, 2, 17),
    (2027, 2): dt.date(2027, 3, 24),
    (2027, 3): dt.date(2027, 4, 21),
    (2027, 4): dt.date(2027, 5, 19),
    # GOV.UK statistics announcements for May-September 2027, all "(confirmed)",
    # last updated 20 November 2026 (read 25 December 2026). Each implies the
    # Tuesday the fallback rule already picks.
    (2027, 5): dt.date(2027, 6, 16),
    (2027, 6): dt.date(2027, 7, 21),
    (2027, 7): dt.date(2027, 8, 18),
    (2027, 8): dt.date(2027, 9, 15),
    (2027, 9): dt.date(2027, 10, 20),
}

#: Release day minus index day: a Wednesday five weeks after a Tuesday.
RELEASE_GAP = dt.timedelta(days=36)


def rule_index_day(year: int, month: int) -> dt.date:
    """Fallback: the Tuesday on the 9th-15th; November keeps its 2nd Tuesday.

    Fits every stated index day. When the 2nd Tuesday is the 8th, ONS moved to
    the 15th in December 2015, December 2020 and September 2026; they kept the
    8th once, in November 2022, when the 15th would have put the release on 21
    December.
    """
    first = dt.date(year, month, 1)
    second = first + dt.timedelta(days=(1 - first.weekday()) % 7 + 7)
    if second.day == 8 and month != 11:
        return second + dt.timedelta(days=7)
    return second


def release_index_day(year: int, month: int) -> dt.date | None:
    """The index day implied by an announced release date, if there is one."""
    release = RELEASE_DATES.get((year, month))
    return release - RELEASE_GAP if release else None


def expected_index_day(year: int, month: int) -> dt.date:
    """Best available index day: stated, then release-implied, then the rule."""
    return (CONFIRMED_INDEX_DAYS.get((year, month))
            or release_index_day(year, month)
            or rule_index_day(year, month))


def alternative_index_day(year: int, month: int) -> dt.date | None:
    """The other candidate Tuesday, for when the expected one turns out wrong.

    None once ONS have stated the day, or when the expected day is neither the
    2nd nor the 3rd Tuesday.
    """
    if (year, month) in CONFIRMED_INDEX_DAYS:
        return None
    expected = expected_index_day(year, month)
    second, third = candidate_index_days(year, month)
    if expected == second:
        return third
    if expected == third:
        return second
    return None


#: Collection days either side of the collection month's expected index day on
#: which the alternative departure is priced as well. That day is when ONS take
#: their quotes; one day each side covers a late or early collection and costs
#: about 130 extra searches a month (~18%).
HEDGE_DAYS = 1


def ons_legs(collection_day: dt.date, haul: HaulCategory,
             hedge_days: int = HEDGE_DAYS) -> Iterator[tuple[Leg, str]]:
    """What to price on one collection day, each leg tagged with its basis.

    "expected": the target month's expected ONS index day, priced every day, so
    the scrape on ONS's own collection day is like-for-like with their quote and
    the days around it average out daily noise.

    "alternative": the target month's other candidate Tuesday, priced only near
    the collection month's index day and only while the target day is unsettled.
    It exists so that a wrong calendar costs a week of precision, not the quote.
    """
    collect_index = expected_index_day(collection_day.year, collection_day.month)
    hedge_today = abs((collection_day - collect_index).days) <= hedge_days
    for months in ADVANCE_MONTHS[haul]:
        target = add_months(collection_day.replace(day=1), months)
        departures = [(expected_index_day(target.year, target.month), "expected")]
        alternative = alternative_index_day(target.year, target.month)
        if hedge_today and alternative is not None:
            departures.append((alternative, "alternative"))
        for dep, basis in departures:
            yield Leg(
                haul=haul,
                months_ahead=months,
                departure_date=dep,
                return_date=return_date(dep, haul),
                days_out=NOMINAL_DAYS_OUT[months],
                days_out_actual=(dep - collection_day).days,
                index_day_ordinal=index_day_ordinal(dep) or 0,
            ), basis


def index_month_departure(departure: dt.date) -> dt.date:
    """Departure-month attribution: the fare belongs to the month it departs."""
    return departure.replace(day=1)


def index_month_collection(collection_day: dt.date) -> dt.date:
    """Collection-month attribution: the fare belongs to the month it was priced."""
    return collection_day.replace(day=1)


def in_collection_window(day: dt.date, start: int = 8, end: int = 21) -> bool:
    """Is `day` inside the daily-collection window?

    The window spans both candidate index days with margin either side, so that
    whichever Tuesday the bulletin later confirms, we already hold a scrape for
    it (and for the days around it, to measure fare drift).
    """
    return start <= day.day <= end

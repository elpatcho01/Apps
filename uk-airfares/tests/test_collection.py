"""Collection prices the departure ONS will price, on every collection day.

Until December 2026 the pull copied the collection day's Tuesday-of-month onto
the target month. ONS collect on the collection month's index day for flights
departing on the target month's index day, and the two need not share an
ordinal. Measured over everything collected to 30 November 2026, the copy priced
ONS's exact quote for 53% of the basket and missed 17% outright.
"""

import datetime as dt

import pytest

from ukairfares import onscal
from ukairfares.onscal import (
    CONFIRMED_INDEX_DAYS,
    RELEASE_DATES,
    alternative_index_day,
    expected_index_day,
    ons_legs,
    release_index_day,
    rule_index_day,
)


def _legs(day, haul):
    return [(leg.months_ahead, leg.departure_date, basis) for leg, basis in ons_legs(day, haul)]


class TestCalendar:
    def test_the_rule_reproduces_every_stated_index_day(self):
        for (y, m), d in CONFIRMED_INDEX_DAYS.items():
            assert rule_index_day(y, m) == d, (y, m)

    def test_releases_come_36_days_after_the_index_day_but_once(self):
        both = set(CONFIRMED_INDEX_DAYS) & set(RELEASE_DATES)
        off = {ym for ym in both
               if (RELEASE_DATES[ym] - CONFIRMED_INDEX_DAYS[ym]).days != 36}
        assert off == {(2025, 12)}

    def test_announced_releases_fix_november_and_december_2026(self):
        assert release_index_day(2026, 11) == dt.date(2026, 11, 10)
        assert release_index_day(2026, 12) == dt.date(2026, 12, 15)
        assert expected_index_day(2026, 12) == dt.date(2026, 12, 15)

    def test_announced_releases_fix_january_to_april_2027(self):
        """GOV.UK announcements: 17 Feb, 24 Mar, 21 Apr and 19 May 2027."""
        assert [expected_index_day(2027, m) for m in (1, 2, 3, 4)] == [
            dt.date(2027, 1, 12), dt.date(2027, 2, 16),
            dt.date(2027, 3, 16), dt.date(2027, 4, 13)]

    def test_announced_releases_for_may_to_september_2027_agree_with_the_rule(self):
        """16 Jun, 21 Jul, 18 Aug, 15 Sep and 20 Oct 2027: no departure moves."""
        assert [release_index_day(2027, m) for m in range(5, 10)] == [
            dt.date(2027, 5, 11), dt.date(2027, 6, 15), dt.date(2027, 7, 13),
            dt.date(2027, 8, 10), dt.date(2027, 9, 14)]
        for m in range(5, 10):
            assert release_index_day(2027, m) == rule_index_day(2027, m), m

    def test_february_and_march_2027_are_3rd_tuesdays_the_rule_would_miss(self):
        assert rule_index_day(2027, 2) == dt.date(2027, 2, 9)
        assert rule_index_day(2027, 3) == dt.date(2027, 3, 9)
        # Still hedged: a 43-day gap, as in December 2025, would mean the 9th.
        assert alternative_index_day(2027, 2) == dt.date(2027, 2, 9)
        assert alternative_index_day(2027, 3) == dt.date(2027, 3, 9)

    def test_march_2027_returns_land_in_the_easter_holidays(self):
        """Easter Sunday is 28 March 2027; English schools break up on the 26th."""
        legs = {leg.haul: leg for leg, b in
                (x for h in ("european", "long_haul") for x in ons_legs(dt.date(2027, 2, 16), h))
                if b == "expected" and leg.months_ahead == 1}
        assert legs["european"].return_date == dt.date(2027, 3, 30)
        assert legs["long_haul"].return_date == dt.date(2027, 4, 6)

    def test_ons_february_collection_day_prices_16_march(self):
        """16 Feb 2027 is when ONS price March's 1-month fares."""
        got = {(k, d) for k, d, b in _legs(dt.date(2027, 2, 16), "domestic") if b == "expected"}
        assert got == {(1, dt.date(2027, 3, 16))}
        got = {(k, d) for k, d, b in _legs(dt.date(2027, 1, 12), "european") if b == "expected"}
        assert (1, dt.date(2027, 2, 16)) in got

    def test_a_stated_day_is_settled(self):
        assert alternative_index_day(2026, 9) is None
        assert alternative_index_day(2027, 1) == dt.date(2027, 1, 19)
        assert alternative_index_day(2027, 6) == dt.date(2027, 6, 8)


class TestWhatACollectionDayPrices:
    def test_ons_collection_day_prices_ons_departures(self):
        """15 Dec 2026: ONS price 12 Jan, 16 Mar and 15 Jun. So must we.

        March is the 16th because its release is 21 April 2027 (36 days on).
        """
        expected = {(k, d) for k, d, b in _legs(dt.date(2026, 12, 15), "long_haul")
                    if b == "expected"}
        assert expected == {(1, dt.date(2027, 1, 12)), (3, dt.date(2027, 3, 16)),
                            (6, dt.date(2027, 6, 15))}

    def test_the_old_ordinal_copy_would_have_missed_january(self):
        old = {leg.departure_date for leg in onscal.legs_for(dt.date(2026, 12, 15), "long_haul", 3)}
        assert old == {dt.date(2027, 1, 19), dt.date(2027, 3, 16), dt.date(2027, 6, 15)}
        assert dt.date(2027, 1, 12) not in old

    @pytest.mark.parametrize("day", range(8, 22))
    def test_every_window_day_prices_the_same_expected_departure(self, day):
        """The whole window now backs ONS's date, not four days of it."""
        got = {(k, d) for k, d, b in _legs(dt.date(2026, 12, day), "european")
               if b == "expected"}
        assert got == {(1, dt.date(2027, 1, 12)), (3, dt.date(2027, 3, 16))}

    def test_the_hedge_is_priced_only_around_the_index_day(self):
        for day, hedged in ((13, False), (14, True), (15, True), (16, True), (17, False)):
            alts = [x for x in _legs(dt.date(2026, 12, day), "european") if x[2] == "alternative"]
            assert bool(alts) == hedged, day
        alts = {(k, d) for k, d, b in _legs(dt.date(2026, 12, 15), "european") if b == "alternative"}
        assert alts == {(1, dt.date(2027, 1, 19)), (3, dt.date(2027, 3, 9))}

    def test_no_hedge_against_a_settled_month(self):
        """11 Aug 2026 collection: September's index day is stated, so 1m is not hedged."""
        one_month = [b for k, d, b in _legs(dt.date(2026, 8, 11), "domestic")]
        assert one_month == ["expected"]

    @pytest.mark.parametrize("haul,gap", [("domestic", 7), ("european", 14), ("long_haul", 21)])
    def test_departures_are_tuesdays_with_the_haul_return(self, haul, gap):
        for leg, _ in ons_legs(dt.date(2026, 12, 15), haul):
            assert leg.departure_date.weekday() == 1
            assert (leg.return_date - leg.departure_date).days == gap
            assert leg.index_day_ordinal in (2, 3)

    def test_cost_is_one_query_per_route_window_off_the_hedge_days(self):
        from ukairfares import panel
        n = sum(1 for r in panel.PANEL for _ in ons_legs(dt.date(2026, 12, 10), r.haul))
        assert n == panel.expected_queries_per_run() == 44


class TestRunPullTagsTheBasis:
    def test_hedge_rows_are_tagged_and_counted(self):
        from tests.test_pipeline import _dry_config
        from ukairfares import panel
        from ukairfares.bq import DryRunWriter
        from ukairfares.providers.mock import MockProvider
        from ukairfares.pull import run_pull

        writer = DryRunWriter()
        summary = run_pull(_dry_config(), scrape_date=dt.date(2026, 12, 15), writer=writer,
                           provider=MockProvider(haul_of={r.code: r.haul for r in panel.PANEL}))
        expected = [r for r in writer.written if r["departure_basis"] == "expected"]
        alternative = [r for r in writer.written if r["departure_basis"] == "alternative"]
        assert len(expected) == 44
        assert summary["alternatives"] == len(alternative) == summary["rows"] - 44 > 0
        assert summary["expected_index_day"] == "2026-12-15"
        assert {r["departure_date"] for r in expected if r["months_ahead"] == 1} == {dt.date(2027, 1, 12)}


class TestDownstreamSeesOneTrip:
    def test_the_view_excludes_hedge_rows(self):
        import pathlib
        sql = (pathlib.Path(__file__).parent.parent / "sql" / "900_current_scrapes_view.sql").read_text()
        assert "COALESCE(s.departure_basis, 'expected') = 'expected'" in sql

    def test_the_all_rows_view_keeps_them(self):
        import pathlib
        sql = (pathlib.Path(__file__).parent.parent / "sql" / "901_current_scrapes_all_view.sql").read_text()
        assert "current_scrapes_all" in sql and "departure_basis" not in sql.split("AS\n", 1)[1]

    def test_reconciliation_reads_expected_rows_only(self):
        from ukairfares.reconcile import PANEL_QUERY
        assert "COALESCE(departure_basis, 'expected') = 'expected'" in PANEL_QUERY


class TestExportShowsBothDepartures:
    def test_per_departure_sections_read_the_all_rows_view_and_carry_the_basis(self):
        from tests.test_export import FakeReader, LIVE_SHAPED, _config
        from ukairfares.export import build_export

        reader = FakeReader(LIVE_SHAPED)
        build_export(reader, _config())
        for fragment in ("sole_candidate", "index_month_departure"):
            sql = next(q for q in reader.queries if fragment in q)
            assert "proj.ds.current_scrapes_all" in sql
            assert "departure_basis" in sql.split("FROM")[0]

    def test_everything_else_still_reads_one_trip_per_route(self):
        from tests.test_export import FakeReader, LIVE_SHAPED, _config
        from ukairfares.export import build_export

        reader = FakeReader(LIVE_SHAPED)
        build_export(reader, _config())
        latest = next(q for q in reader.queries if "SELECT d FROM latest" in q)
        assert "proj.ds.current_scrapes`" in latest

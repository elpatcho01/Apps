"""Monthly reconciliation.

Once ONS confirm the index day, pull the panel rows collected on that day and
aggregate them into a reconstructed sub-index per haul category.

Two things are computed in parallel rather than decided in advance, because
neither is settled by public documentation:

  * **Attribution.** Does a fare belong to the month it *departs* or the month
    it was *collected*? The brief asserts departure-month; standard CPI practice
    would suggest collection-month. Both are computed, tagged in
    `attribution_rule`, and left for validation to settle empirically against
    ONS's published sub-indices.
  * **Aggregation.** Mean, median and geometric mean are all computed. ONS use a
    Jevons (geometric mean) elementary aggregate for most CPI items, so the
    geometric mean is the most likely match, but the mean and median are cheap
    to carry and let us check.

If no scrape exists on the confirmed index day, the nearest available date is
substituted and the substitution is recorded (`index_day_exact`,
`index_day_offset_days`) rather than hidden -- fares drift materially over a few
days, so a reader needs to know the reconstruction is standing on a proxy date.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import math
import statistics
import sys
import uuid
from decimal import Decimal
from typing import Any, Iterable

from . import bq, index, panel
from .config import Config, ConfigError, PIPELINE_VERSION
from .onscal import HaulCategory, add_months, candidate_index_days
from .onsfetch import BulletinNotPublished, IndexDayNotFound, IndexDayResult, fetch_index_day

log = logging.getLogger("ukairfares.reconcile")

HAULS: tuple[HaulCategory, ...] = ("domestic", "european", "long_haul")
ATTRIBUTION_RULES = ("departure_month", "collection_month")
SELECTION_RULES = ("ons_target_time", "cheapest")


def _gha_notice(level: str, message: str) -> None:
    print(f"::{level}::{message}", file=sys.stderr, flush=True)


#: Rows for one collection date, restricted to a SINGLE run.
#:
#: The panel is append-only and a date can legitimately carry several runs -- a
#: manual re-run, a retry after a failure, or simply clicking dispatch twice.
#: Without this restriction every route on that date is counted once per run:
#: the mean is roughly unchanged but n_observations is inflated, which
#: misrepresents coverage and would let a duplicated day outvote a clean one.
#: The most recent run for the date is the one reconciliation uses.
PANEL_QUERY = """
WITH latest_run AS (
  SELECT run_id
  FROM `{table}`
  WHERE scrape_date = @scrape_date
  ORDER BY scrape_ts DESC
  LIMIT 1
)
SELECT
  route,
  haul_category,
  scrape_date,
  days_out,
  months_ahead,
  departure_date,
  index_month_departure,
  index_month_collection,
  price_gbp,
  price_cheapest_gbp,
  is_cached_source,
  status
FROM `{table}`
WHERE scrape_date = @scrape_date
  AND run_id = (SELECT run_id FROM latest_run)
  AND status = 'ok'
  AND price_gbp IS NOT NULL
  -- One departure per route and window: the hedge rows of sql/011 are a second
  -- trip, and averaging them in would reconstruct neither.
  AND COALESCE(departure_basis, 'expected') = 'expected'
"""

NEAREST_DATE_QUERY = """
SELECT scrape_date, COUNT(*) AS n
FROM `{table}`
WHERE scrape_date BETWEEN @lo AND @hi
  AND status = 'ok'
GROUP BY scrape_date
ORDER BY ABS(DATE_DIFF(scrape_date, @target, DAY)), scrape_date
LIMIT 1
"""

#: The earliest date the panel holds anything usable, used only to explain an
#: absence. See `NoCollectionYet`.
COLLECTION_START_QUERY = """
SELECT MIN(scrape_date) AS first_day
FROM `{table}`
WHERE status = 'ok'
"""


#: Which elementary formula corresponds to which aggregation of levels. Median
#: is absent deliberately: there is no standard CPI elementary aggregate that is
#: a median of relatives, and inventing one to fill the column would put a number
#: with no methodology behind it next to two that have.
_FORMULA_FOR_AGG = {"mean": "dutot", "geometric_mean": "jevons"}


def _relatives(
    base: dict[str, float], current: dict[str, float]
) -> dict[str, index.PriceRelative]:
    """Matched-sample relatives, or nothing where one cannot be defended.

    `price_relative` raises below `min_matched` routes, which is the correct
    behaviour and not an error here: a first month has no base, and a month whose
    basket barely overlaps the last one should carry no relative rather than a
    fragile one. Both arrive as an empty dict and leave the columns NULL.
    """
    if not base or not current:
        return {}
    out: dict[str, index.PriceRelative] = {}
    for formula in ("jevons", "dutot"):
        try:
            out[formula] = index.price_relative(base, current, formula)
        except index.IndexError_ as exc:
            log.info("no %s relative (%s)", formula, exc)
    return out


def _previous_month_of(rows: list[dict[str, Any]], key: str) -> dt.date | None:
    months = {r[key] for r in rows if r.get(key)}
    return max(months) if months else None


class NoCollectionYet(Exception):
    """Asked to reconstruct a month from before collection started.

    This exists to keep one specific absence out of the error path. Reconcile is
    scheduled to attempt the *previous* month daily from the 15th to the 25th, so
    in the pipeline's first weeks it is repeatedly asked for a month whose index
    day predates the very first scrape. There is no data and there never will be
    -- you cannot go back and collect July's index-day fares in August -- so
    failing is both useless and actively harmful: five or six red runs in the
    first fortnight is exactly how someone learns to ignore Actions
    notifications, and this pipeline's survival depends on those being read (see
    the 60-day inactivity trap in the README).

    The distinction that matters, mirroring the bulletin split already made in
    `main`:

      * index month predates collection    -> exit 0, notice   (expected)
      * collection covered it but no rows  -> exit 1, error    (puller broke)

    Collapsing those two would mean a genuinely broken puller looked identical to
    being new, and a month would be skipped in silence.
    """


def _geometric_mean(values: Iterable[float]) -> float | None:
    vals = [v for v in values if v > 0]
    if not vals:
        return None
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


def _quantise(value: float | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(f"{value:.4f}")


def resolve_scrape_date(
    reader, table: str, index_day: dt.date, *, window_days: int = 7
) -> tuple[dt.date | None, int]:
    """Find the usable scrape date closest to the confirmed index day."""
    rows = reader.query(
        NEAREST_DATE_QUERY.format(table=table),
        {
            "lo": index_day - dt.timedelta(days=window_days),
            "hi": index_day + dt.timedelta(days=window_days),
            "target": index_day,
        },
    )
    if not rows:
        return None, 0
    chosen = rows[0]["scrape_date"]
    if isinstance(chosen, dt.datetime):
        chosen = chosen.date()
    return chosen, (chosen - index_day).days


def collection_start(reader, table: str) -> dt.date | None:
    """The earliest date with a usable scrape, or None if there are none."""
    rows = reader.query(COLLECTION_START_QUERY.format(table=table))
    if not rows:
        return None
    first = rows[0].get("first_day")
    if isinstance(first, dt.datetime):
        return first.date()
    return first


def aggregate(
    rows: list[dict[str, Any]],
    *,
    index_day: IndexDayResult,
    scrape_date_used: dt.date,
    offset_days: int,
    run_id: str,
    computed_ts: dt.datetime,
    previous_rows: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Build every (attribution x selection x aggregation) reconstruction row.

    Also emits a weighted `haul_category = "all"` row per combination, using the
    ONS sub-index weights.

    A caveat on that aggregate, stated here because it is easy to misread: it is
    a weight-weighted mean of the three haul *levels*, and the month-on-month
    change of a weighted level is not the same as the weighted mean of the three
    changes -- long-haul's much larger absolute fares dominate the former
    regardless of its weight. The statistically correct aggregate needs two
    months in hand, so it is computed in `validate.py`, which has them. This row
    is a convenience level, not the headline.
    """
    out: list[dict[str, Any]] = []
    expected = {h: len(panel.routes_by_haul(h)) for h in HAULS}

    # The previous index month's rows, grouped by the cell they belong to. They
    # come from a different scrape date, one collection month earlier, so for any
    # (haul, window) they ARE the previous index month by construction -- no
    # filtering by month is needed or wanted.
    previous: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for r in previous_rows or []:
        if r.get("months_ahead"):
            previous.setdefault((r["haul_category"], r["months_ahead"]), []).append(r)

    # Weights are keyed by year and carried forward, matching how CPI weights
    # are set annually. Placeholders are permitted here but the flag propagates
    # to every row, so validation can refuse to treat the result as evidence.
    weights_cache: dict[int, panel.Weights | None] = {}

    def weights_for(year: int) -> panel.Weights | None:
        if year not in weights_cache:
            try:
                weights_cache[year] = panel.load_weights(year, allow_placeholder=True)
            except (FileNotFoundError, ValueError) as exc:
                log.warning("no weights for %d (%s); skipping weighted aggregate", year, exc)
                weights_cache[year] = None
        return weights_cache[year]

    for attribution in ATTRIBUTION_RULES:
        key = (
            "index_month_departure"
            if attribution == "departure_month"
            else "index_month_collection"
        )
        months = sorted({r[key] for r in rows if r.get(key)})
        for index_month in months:
            month_rows = [r for r in rows if r.get(key) == index_month]
            for haul in HAULS:
                for window in sorted(
                    {r["months_ahead"] for r in month_rows
                     if r["haul_category"] == haul and r.get("months_ahead")}
                ):
                    haul_rows = [
                        r for r in month_rows
                        if r["haul_category"] == haul and r["months_ahead"] == window
                    ]
                    if not haul_rows:
                        continue
                    for selection_rule in SELECTION_RULES:
                        price_col = (
                            "price_gbp" if selection_rule == "ons_target_time" else "price_cheapest_gbp"
                        )
                        prices = [
                            float(r[price_col]) for r in haul_rows if r.get(price_col) is not None
                        ]
                        if not prices:
                            continue

                        # The matched-sample relative, against the same cell in
                        # the previous index month. Computed per ROUTE and only
                        # over routes priced in both months -- differencing the
                        # levels below would read a dropped route as a price
                        # move, which is the failure index.matched_pairs exists
                        # to prevent and which was live until this was wired in.
                        current_by_route = {
                            r["route"]: float(r[price_col])
                            for r in haul_rows if r.get(price_col) is not None
                        }
                        base_by_route = {
                            r["route"]: float(r[price_col])
                            for r in previous.get((haul, window), [])
                            if r.get(price_col) is not None
                        }
                        relatives = _relatives(base_by_route, current_by_route)
                        prev_month = _previous_month_of(previous.get((haul, window), []), key)

                        mean = statistics.fmean(prices)
                        median = statistics.median(prices)
                        geomean = _geometric_mean(prices)

                        for agg_method, value in (
                            ("mean", mean),
                            ("median", median),
                            ("geometric_mean", geomean),
                        ):
                            if value is None:
                                continue
                            # An arithmetic mean of levels pairs with Dutot (a
                            # ratio of means) and a geometric mean with Jevons
                            # (a geometric mean of relatives): the same question
                            # asked two ways. Median has no standard elementary
                            # analogue, so it carries no relative rather than an
                            # invented one.
                            rel = relatives.get(_FORMULA_FOR_AGG.get(agg_method))
                            out.append(
                                {
                                    "index_month": index_month,
                                        "haul_category": haul,
                                    "months_ahead": window,
                                    "confirmed_index_day": index_day.index_day,
                                    "reconstructed_value": _quantise(value),
                                    "n_observations": len(prices),
                                    "published_ons_value": None,
                                    "computed_ts": computed_ts,
                                    "attribution_rule": attribution,
                                    "selection_rule": selection_rule,
                                    "agg_method": agg_method,
                                    "price_relative": _quantise(rel.value) if rel else None,
                                    "relative_formula": rel.formula if rel else None,
                                    "n_matched_routes": rel.n_matched if rel else None,
                                    "n_unmatched_routes": rel.n_unmatched if rel else None,
                                    "prev_index_month": prev_month if rel else None,
                                    "mean_fare_gbp": _quantise(mean),
                                    "median_fare_gbp": _quantise(median),
                                    "geomean_fare_gbp": _quantise(geomean),
                                    "index_day_exact": offset_days == 0,
                                    "scrape_date_used": scrape_date_used,
                                    "index_day_offset_days": offset_days,
                                    "n_routes": len({r["route"] for r in haul_rows}),
                                    "n_expected_routes": expected[haul],
                                    "weights_are_placeholder": (
                                        w.is_placeholder
                                        if (w := weights_for(index_month.year))
                                        else None
                                    ),
                                    "source_is_cached": any(
                                        bool(r.get("is_cached_source")) for r in haul_rows
                                    ),
                                    "pipeline_version": PIPELINE_VERSION,
                                    "is_current": True,
                                    "run_id": run_id,
                                }
                            )

    out.extend(_weighted_aggregates(out, weights_for, run_id=run_id, computed_ts=computed_ts))
    return out


def _weighted_aggregates(
    haul_rows: list[dict[str, Any]],
    weights_for,
    *,
    run_id: str,
    computed_ts: dt.datetime,
) -> list[dict[str, Any]]:
    """Combine the three haul rows into a weighted `haul_category = "all"` row.

    Requires all three hauls to be present for a given combination -- a
    two-thirds aggregate weighted as if it were whole would be misleading, so
    incomplete combinations are skipped rather than partially weighted.

    In practice this means only the 1-month window produces an "all" row: it is
    the sole advance window ONS collect for every haul category. Domestic has no
    3- or 6-month series to weight against.
    """
    grouped: dict[tuple, dict[str, dict[str, Any]]] = {}
    for row in haul_rows:
        key = (
            row["index_month"],
            row.get("months_ahead"),
            row["attribution_rule"],
            row["selection_rule"],
            row["agg_method"],
        )
        grouped.setdefault(key, {})[row["haul_category"]] = row

    out: list[dict[str, Any]] = []
    for (index_month, window, attribution, selection_rule, agg_method), by_haul in grouped.items():
        if set(by_haul) != set(HAULS):
            log.debug(
                "skipping weighted aggregate for %s/%s: only %s present",
                index_month,
                agg_method,
                sorted(by_haul),
            )
            continue
        weights = weights_for(index_month.year)
        if weights is None:
            continue
        shares = weights.normalised()
        parts = [
            (float(by_haul[h]["reconstructed_value"]), shares.get((h, window)))
            for h in HAULS
        ]
        if any(share is None for _, share in parts):
            log.debug(
                "no weight for window %s in %s; skipping weighted aggregate",
                window, weights.year,
            )
            continue
        total_share = sum(share for _, share in parts)
        if total_share <= 0:
            continue
        # Re-normalise across the hauls present at this window, so the aggregate
        # is a proper weighted mean of what it actually covers.
        value = sum(v * share for v, share in parts) / total_share
        template = by_haul["long_haul"]
        out.append(
            {
                **template,
                "haul_category": "all",
                "months_ahead": window,
                "reconstructed_value": _quantise(value),
                "n_observations": sum(by_haul[h]["n_observations"] for h in HAULS),
                "mean_fare_gbp": None,
                "median_fare_gbp": None,
                "geomean_fare_gbp": None,
                "n_routes": sum(by_haul[h]["n_routes"] for h in HAULS),
                "n_expected_routes": sum(by_haul[h]["n_expected_routes"] for h in HAULS),
                "weights_are_placeholder": weights.is_placeholder,
                "source_is_cached": any(by_haul[h]["source_is_cached"] for h in HAULS),
                "computed_ts": computed_ts,
                "run_id": run_id,
            }
        )
    return out


def run_reconcile(
    config: Config,
    *,
    index_month: dt.date,
    index_day_override: dt.date | None = None,
    reader=None,
    writer: bq.Writer | None = None,
) -> dict[str, Any]:
    run_id = uuid.uuid4().hex
    computed_ts = dt.datetime.now(dt.timezone.utc)

    if index_day_override is not None:
        from .onscal import index_day_ordinal

        ordinal = index_day_ordinal(index_day_override)
        if ordinal not in (2, 3):
            _gha_notice(
                "warning",
                f"--index-day {index_day_override} is not the 2nd or 3rd Tuesday of "
                f"{index_month:%B %Y}; proceeding because it was given explicitly",
            )
        index_day = IndexDayResult(
            index_month=index_month.replace(day=1),
            index_day=index_day_override,
            ordinal=ordinal or 0,
            source_url="",
            evidence="supplied via --index-day",
        )
    else:
        index_day = None  # resolved below, once we know we actually need it

    if reader is None:
        reader = bq.BigQueryWriter(config.project)
    writer = writer or bq.build_writer(config)

    # Whether this month predates the panel is knowable WITHOUT the bulletin: the
    # index day is always the 2nd or 3rd Tuesday, so the last date that could
    # possibly matter is the 3rd Tuesday plus the substitution window.
    #
    # Establishing that first matters because of what happened on 2026-08-19. The
    # July bulletin published, the parser could not read it, and the run went red
    # -- over a July index day that could never have been used, since collection
    # began 2026-08-17. We failed loudly on the answer to a question we had no
    # use for. Order the checks so the loud failure lands only where it changes
    # something.
    _, third_tuesday = candidate_index_days(index_month.year, index_month.month)
    first_day = collection_start(reader, config.scrapes_ref)
    predates = first_day is None or first_day > third_tuesday + dt.timedelta(days=7)

    if index_day is None:
        try:
            index_day = fetch_index_day(index_month)
        except IndexDayNotFound:
            if not predates:
                raise
            # The parse is broken and that is worth knowing -- next month it will
            # be fatal -- but it cannot be acted on for a month with no data, and
            # a red run for something unfixable teaches people to ignore the red.
            raise NoCollectionYet(
                f"{index_month:%B %Y} predates the panel, so it cannot be reconstructed "
                "regardless. Noting separately that the bulletin did not parse: that "
                "WILL fail the run once collection covers the month being reconciled. "
                "Run the reconcile workflow with dump_bulletin to see the page."
            ) from None
        log.info("confirmed index day: %s (%s)", index_day.index_day, index_day.source_url)
        log.info("evidence: %s", index_day.evidence)

    if predates:
        raise NoCollectionYet(
            f"collection {'has not started' if first_day is None else f'started {first_day}'}, "
            f"after the {index_month:%B %Y} collection window closed. This month predates "
            "the panel and always will."
        )

    scrape_date_used, offset = resolve_scrape_date(reader, config.scrapes_ref, index_day.index_day)
    if scrape_date_used is None:
        # `predates` is already false here, so collection was running and simply
        # produced nothing near the index day. That is a real gap.
        raise RuntimeError(
            f"no usable scrapes within a week of {index_day.index_day}, though collection "
            f"has been running since {first_day}. Did the daily puller run during the "
            "collection window?"
        )
    if offset != 0:
        _gha_notice(
            "warning",
            f"no scrape on the confirmed index day {index_day.index_day}; "
            f"using {scrape_date_used} ({offset:+d} days). Fare drift will bias this month.",
        )

    rows = reader.query(
        PANEL_QUERY.format(table=config.scrapes_ref), {"scrape_date": scrape_date_used}
    )
    log.info("%d panel rows on %s", len(rows), scrape_date_used)
    if not rows:
        raise RuntimeError(f"no successful panel rows on {scrape_date_used}")

    # The previous index month, for the matched-sample relative. Resolved the
    # same way as the current one -- nearest usable scrape to the index day a
    # month earlier -- so a missed collection day degrades to a nearby date
    # rather than to no relative at all.
    #
    # Allowed to come back empty and never allowed to fail the run: a first
    # month legitimately has no base, and reconciliation of THIS month must not
    # depend on the previous one being readable. Absent a base the relative
    # columns are NULL and validation falls back to differencing levels, which
    # is what it did for every row written before this existed.
    previous_rows: list[dict[str, Any]] = []
    try:
        prev_target = add_months(index_day.index_day, -1)
        prev_date, prev_offset = resolve_scrape_date(
            reader, config.scrapes_ref, prev_target
        )
        if prev_date is not None:
            previous_rows = reader.query(
                PANEL_QUERY.format(table=config.scrapes_ref),
                {"scrape_date": prev_date},
            )
            log.info(
                "%d rows from %s (%+d days off the previous index day) for the relative",
                len(previous_rows), prev_date, prev_offset,
            )
        else:
            log.info("no usable scrape near %s; this month carries no relative",
                     prev_target)
    except Exception as exc:  # noqa: BLE001 - a missing base must not fail the month
        log.warning("could not read the previous index month (%s); "
                    "reconstructions will carry no relative", exc)

    out = aggregate(
        rows,
        index_day=index_day,
        scrape_date_used=scrape_date_used,
        offset_days=offset,
        run_id=run_id,
        computed_ts=computed_ts,
        previous_rows=previous_rows,
    )
    written = writer.append(
        config.index_ref if not config.dry_run else "reconstructed_index", out
    )

    summary = {
        "run_id": run_id,
        "index_month": index_month.strftime("%Y-%m-01"),
        "confirmed_index_day": index_day.index_day.isoformat(),
        "index_day_ordinal": index_day.ordinal,
        "scrape_date_used": scrape_date_used.isoformat(),
        "index_day_offset_days": offset,
        "panel_rows": len(rows),
        "reconstruction_rows": written,
        "source_url": index_day.source_url,
    }
    log.info("summary: %s", json.dumps(summary))
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reconstruct a month's air fare sub-indices.")
    parser.add_argument(
        "--index-month",
        type=lambda s: dt.datetime.strptime(s, "%Y-%m").date().replace(day=1),
        default=None,
        help="Month to reconstruct, YYYY-MM. Defaults to last month.",
    )
    parser.add_argument(
        "--index-day",
        type=dt.date.fromisoformat,
        default=None,
        help="Skip the bulletin fetch and use this confirmed index day (YYYY-MM-DD).",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    index_month = args.index_month or add_months(dt.date.today().replace(day=1), -1)

    try:
        config = Config.from_env()
    except ConfigError as exc:
        _gha_notice("error", f"configuration error: {exc}")
        return 2

    try:
        summary = run_reconcile(
            config, index_month=index_month, index_day_override=args.index_day
        )
    except BulletinNotPublished as exc:
        # Not an error: we are simply early. Exit clean so the scheduled run is
        # a no-op until ONS publish.
        _gha_notice("notice", str(exc))
        log.info("%s -- nothing to do yet", exc)
        return 0
    except NoCollectionYet as exc:
        # Also not an error: the month is simply older than the panel. Exit clean
        # so the pipeline's first weeks are not a wall of red runs.
        _gha_notice("notice", f"nothing to reconstruct: {exc}")
        log.info("%s", exc)
        return 0
    except IndexDayNotFound as exc:
        # This IS an error: the bulletin exists but our parser could not read it.
        # Silence here would mean quietly skipping a month forever.
        _gha_notice("error", f"could not parse index day: {exc}")
        log.error("%s", exc)
        return 1
    except Exception as exc:  # noqa: BLE001
        _gha_notice("error", f"reconciliation failed: {exc}")
        log.exception("reconciliation failed")
        return 1

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

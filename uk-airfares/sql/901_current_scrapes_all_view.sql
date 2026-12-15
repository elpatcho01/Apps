-- `current_scrapes` with the hedge rows kept.
--
-- Same latest-run-per-date rule as 900, without the departure_basis filter. For
-- analysis that compares the expected and alternative departures -- how much the
-- index-day choice is worth -- and for the export's per-departure sections, which
-- group by departure date and so never mix the two. Anything that averages per
-- route and window must use `current_scrapes`.

CREATE OR REPLACE VIEW `${PROJECT}.${DATASET}.current_scrapes_all` AS
WITH latest_run AS (
  SELECT scrape_date, run_id
  FROM (
    SELECT
      scrape_date,
      run_id,
      ROW_NUMBER() OVER (PARTITION BY scrape_date ORDER BY scrape_ts DESC) AS rn
    FROM (SELECT DISTINCT scrape_date, run_id, scrape_ts FROM `${PROJECT}.${DATASET}.airfare_scrapes`)
  )
  WHERE rn = 1
)
SELECT s.*
FROM `${PROJECT}.${DATASET}.airfare_scrapes` AS s
JOIN latest_run AS l
  ON s.scrape_date = l.scrape_date AND s.run_id = l.run_id;

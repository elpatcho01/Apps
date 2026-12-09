-- Which departure a row prices: ONS's expected index day, or a hedge against it.
--
-- Collection used to copy the collection day's Tuesday-of-month onto the target
-- month, so a 3rd-Tuesday scrape priced the 3rd Tuesday a month on. ONS do not:
-- they collect on the collection month's index day for flights departing on the
-- target month's index day, and the two need not share an ordinal (15 Dec 2026
-- is a 3rd Tuesday, 12 Jan 2027 a 2nd). From December 2026 every collection day
-- prices the target month's EXPECTED index day (onscal.expected_index_day).
--
-- Near the collection month's own index day -- when ONS take their quotes -- the
-- target month's other candidate Tuesday is priced too, while that month's index
-- day is unconfirmed. Those rows are "alternative". They exist so that a wrong
-- calendar costs a week of precision rather than the quote, and they must never
-- be averaged in with the expected rows: `current_scrapes` excludes them, and
-- `current_scrapes_all` keeps them for analysis that wants both.
--
-- Nullable and additive. Rows written before this carry NULL and are treated as
-- "expected", which is what they were: one departure per route and window.
ALTER TABLE `${PROJECT}.${DATASET}.airfare_scrapes`
  ADD COLUMN IF NOT EXISTS departure_basis STRING
    OPTIONS(description="expected: the target month's expected ONS index day; alternative: its other candidate Tuesday, a hedge priced near the collection month's index day. NULL before December 2026 means expected.");

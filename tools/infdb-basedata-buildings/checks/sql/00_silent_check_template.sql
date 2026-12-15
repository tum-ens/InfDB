-- name: <check_name>
-- tool: infdb-basedata-buildings
-- severity: warn|error
-- description: <one sentence stating the expectation this check enforces>
-- threshold: 0
-- owner: <your name>
--
-- Header field reference:
--   name        Unique identifier for this check. Used in logs, in the
--               generated docs page, and to tell checks apart.
--   tool        The tool this check belongs to (matches the directory the
--               check lives under).
--   severity    What happens when the check is not passed:
--                 warn  - logged as a warning, the pipeline keeps running.
--                 error - logged as an error and the tool run fails.
--   description - What the check verifies and why it matters, in plain
--               language. This is what shows up in the docs page.
--   threshold   Share of violations still accepted, in percent: a number from
--               0 to 100, decimals allowed (e.g. 0.2). 0 means no violation at
--               all is accepted; 10 means the check fails when more than 10 %
--               are violations.
--   owner       Who defined the check / who to ask about it.
--
-- Copy this file, rename it to something descriptive, fill in the header
-- above, and replace the SELECT below with a query scoped to {ags} that
-- returns one row per violation (the columns are free to choose, whatever
-- helps identify and investigate the offending rows).
--
-- With a threshold above 0 the query must also return a column "total", the
-- number of checked items, counted before the violations are filtered:
--
--   SELECT s.id, s.total
--   FROM (
--       SELECT t.*, count(*) OVER () AS total
--       FROM {output_schema}.<table> t
--       WHERE t.gemeindeschluessel = '{ags}'
--   ) s
--   WHERE <condition that identifies a violation>;
SELECT
    *
FROM {output_schema}.<table> t
WHERE t.gemeindeschluessel = '{ags}'
  AND <condition that identifies a violation>;

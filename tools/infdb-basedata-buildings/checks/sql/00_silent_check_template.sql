-- name: <check_name>
-- tool: infdb-basedata-buildings
-- severity: warn|error
-- description: <one sentence stating the expectation this check enforces>
-- threshold: <max number of violations still considered acceptable>
-- owner: <your name>
--
-- Header field reference:
--   name        Unique identifier for this check. Used in logs, in the
--               generated docs page, and to tell checks apart.
--   tool        The tool this check belongs to (matches the directory the
--               check lives under).
--   severity    How a violation of this check should be treated once it is
--               above threshold:
--                 warn  - logged as a warning, the pipeline keeps running.
--                 error - logged as an error; intended for violations that
--                         call the run's correctness into question.
--   description - What the check verifies and why it matters, in plain
--               language. This is what shows up in the docs page.
--   threshold   The number of violating rows still tolerated before the
--               check is reported as failed (0 means zero tolerance).
--   owner       Who defined the check / who to ask about it.
--
-- Copy this file, rename it to something descriptive, fill in the header
-- above, and replace the SELECT below with a query scoped to {ags} that
-- returns one row per violation (the columns are free to choose — whatever
-- helps identify and investigate the offending rows).
SELECT
    *
FROM {output_schema}.<table> t
WHERE t.gemeindeschluessel = '{ags}'
  AND <condition that identifies a violation>;

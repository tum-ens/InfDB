# Data-Quality Checks

A check is a read-only SQL file in `checks/sql/` of a tool. It returns the rows that break an expectation. The checks run only with `SILENT_CHECKS=on` (the weekly pipeline, or locally), never in normal or daily runs.

## When to add a check

- **After a bug:** You fixed an error found in a tool. Add the check that would have caught it.
- **With a new feature:** You added a feature to a tool. Add the check that shows it works.

## Before you write one

1. Read the checks in `tools/<tool>/checks/sql/` first.
2. Same question as an existing check: do not write a new one.
3. Partly the same question: extend the existing check.
4. A different question: copy the template and write a new check.

The same point must not be checked in two checks.

## How to write one

1. Copy `tools/_framework/checks/sql/00_silent_check_template.sql` into `tools/<tool>/checks/sql/` and rename it.
2. Fill in the header (`name`, `tool`, `severity`, `description`, `threshold`, `owner`). The template explains each field.
3. `threshold` is the share of violations still accepted, in percent. With a threshold above 0 the query must also return a column `total` with the number of checked items.
4. Regenerate the docs page: `uv run python -m pyinfdb.checks.docs <tool>`.
5. Run the tool with `SILENT_CHECKS=on` and check the log.

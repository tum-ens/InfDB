# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-ways` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. A check passes when the number of returned rows is at most its `threshold`.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python3 tools/infdb-basedata-ways/checks/gen_check_docs.py`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `ways_without_connection` | warn | 0 | kadir | Every way should be connected to at least one building through a connection line. |

## `ways_without_connection`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/ways_without_connection.sql`

Every way should be connected to at least one building through a connection line.

```sql
-- name: ways_without_connection
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every way should be connected to at least one building through a connection line.
-- threshold: 0
-- owner: kadir
SELECT
    w.id,
    w.ags,
    w.klasse,
    w.objektart,
    w.length_geo
FROM {output_schema}.ways_per_junction w
WHERE w.ags = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.connection_lines cl
      WHERE cl.ags = w.ags
        AND cl.connected_way_id = w.id
  );
```

# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-ways` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. A check passes when the number of returned rows is at most its `threshold`.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python3 tools/infdb-basedata-ways/checks/gen_check_docs.py`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `buildings_without_connection_line` | warn | 0 | kadir | Every building should have a connection line to its assigned way. |

## `buildings_without_connection_line`

- **Tool:** `infdb-basedata-ways`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/buildings_without_connection_line.sql`

Every building should have a connection line to its assigned way.

```sql
-- name: buildings_without_connection_line
-- tool: infdb-basedata-ways
-- severity: warn
-- description: Every building should have a connection line to its assigned way.
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.assigned_way_id
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND NOT EXISTS (
      SELECT 1
      FROM {output_schema}.connection_lines cl
      WHERE cl.ags = b.gemeindeschluessel
        AND cl.connected_way_id = b.assigned_way_id
  );
```

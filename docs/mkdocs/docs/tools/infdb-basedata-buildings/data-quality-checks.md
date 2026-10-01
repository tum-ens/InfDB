# Data Quality Checks

This page lists the data-quality checks for the `infdb-basedata-buildings` tool. Each check is a read-only, AGS-scoped SQL statement that runs after the tool's pipeline has finished and returns the rows that violate an expectation. A check passes when the number of returned rows is at most its `threshold`.

This page is generated from the check files under `checks/sql`; do not edit it by hand. Regenerate it with `uv run python3 tools/infdb-basedata-buildings/checks/gen_check_docs.py`.

## Overview

| Check | Severity | Threshold | Owner | Description |
|-------|----------|-----------|-------|-------------|
| `floor_area_range` | warn | 0 | kadir | Building footprint area must be physically plausible (0 < area <= 100000 m²). |

## `floor_area_range`

- **Tool:** `infdb-basedata-buildings`
- **Severity:** warn
- **Threshold:** 0
- **Owner:** kadir
- **Source:** `checks/sql/floor_area_range.sql`

Building footprint area must be physically plausible (0 < area <= 100000 m²).

```sql
-- name: floor_area_range
-- tool: infdb-basedata-buildings
-- severity: warn
-- description: Building footprint area must be physically plausible (0 < area <= 100000 m²).
-- threshold: 0
-- owner: kadir
SELECT
    b.id,
    b.gemeindeschluessel,
    b.floor_area
FROM {output_schema}.buildings b
WHERE b.gemeindeschluessel = '{ags}'
  AND (b.floor_area IS NULL OR b.floor_area <= 0 OR b.floor_area > 100000);
```

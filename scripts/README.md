# FDW pushdown benchmark

`fdw_pushdown_benchmark.py` compares the same municipality-scoped spatial
`COUNT(*)` query in three modes:

- Local table (no FDW)
- Foreign table without PostGIS pushdown
- Foreign table with PostGIS pushdown

It reports each mode's median runtime, individual samples, and row count. The
query applies `ST_DWithin(geom, ST_Centroid(geom), 1)` and filters by AGS; it is
a repeatable benchmark workload, not a general-purpose performance test.

## Requirements

- Run from the repository root so the script can load
  `configs/config-infdb-import.yml`.
- Python 3.12 and the project dependencies. With `uv`, prepare the environment
  from the repository root:

  ```bash
  uv sync
  ```

- A running local InfDB PostgreSQL database configured for `infdb-import`.
- An accessible central database configured under `fdw.central_db`, with the
  selected relation available in the configured `fdw.foreign_schema`.
- PostGIS on the remote database for the pushdown case. The PostgreSQL FDW
  server must support the `extensions` option for PostGIS pushdown.
- The database user needs permission to create FDW servers, user mappings, and
  schemas, and to import foreign tables.

## Run

Run from the repository root:

```bash
uv run python scripts/fdw_pushdown_benchmark.py --help
```

List AGS codes present in `basedata.buildings`:

```bash
uv run python scripts/fdw_pushdown_benchmark.py --list-ags
```

Run three repetitions for a specific municipality and relation:

```bash
uv run python scripts/fdw_pushdown_benchmark.py \
  --ags 091620000000 \
  --runs 3 \
  --relation basedata.buildings
```

Available arguments:

| Argument | Description |
| --- | --- |
| `--ags AGS` | Municipality to benchmark. If omitted, the script selects the AGS with the most rows in `basedata.buildings`. |
| `--runs N` | Repetitions per mode; defaults to `3`. |
| `--relation SCHEMA.TABLE` | Spatial relation to benchmark. If omitted, the script searches `basedata` and `opendata` for a supported buildings/ways table. |
| `--list-ags` | List AGS codes and building counts from `basedata.buildings`, then exit. |

The local relation must have a municipality key (`gemeindeschluessel` or
`ags`) and a geometry column (`geom` or `geometry`). The corresponding foreign
relation must expose compatible columns.

## Important: database changes

This is not a read-only benchmark. It creates or configures FDW servers and
user mappings. To import foreign tables, it **drops and recreates** the local
schemas `fdw_no_pushdown` and the configured `fdw.local_schema` (commonly
`opendata_fdw`). The pushdown case can also alter the configured FDW server's
`extensions` option.

Do not run it against a shared or production database unless those schema and
server changes are acceptable. Use a disposable development database or take a
backup first. The script may skip FDW modes if the remote database is
unavailable or pushdown is unsupported; in that case, inspect the printed
warnings and benchmark results.

## Interpreting results

Compare the median seconds for each mode; lower is faster. The script prints
relative runtime ratios against the local/no-FDW baseline when all three modes
complete. Ratios below `1.0x` indicate a faster runtime than the baseline.
Repeated runs may benefit from database and operating-system caches, so compare
results from the same setup and treat small differences cautiously.

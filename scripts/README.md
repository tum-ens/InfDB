# FDW pushdown benchmark

For a complete no-copy Munich experiment, including provider coverage metadata
and metadata-routed queries, see
[the Munich FDW experiment guide](../docs/mkdocs/docs/development/fdw-munich-experiment.md).

`fdw_pushdown_benchmark.py` compares the same municipality-scoped spatial
`COUNT(*)` query in three modes without copying the source table into InfDB:

- Direct query to the existing source database
- Foreign table without PostGIS pushdown
- Foreign table with PostGIS pushdown

Use `--skip-no-pushdown` when geometry transfer makes the no-pushdown case too
slow; direct and pushdown modes are still measured independently. Repeat
`--relation` to benchmark several spatial relations in one run.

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

- A running InfDB PostgreSQL database configured for `infdb-import` (the FDW
  destination).
- The existing PostGIS source database must be reachable both from the host
  running the script and from the InfDB container. Configure `fdw.central_db`
  to point to that source. For the setup with the source on host port 5432, keep
  `host: host.docker.internal` for the container's FDW connection and set
  `port: 5432`, `db: postgres`, and the source credentials. The script maps
  `host.docker.internal` to `localhost` for its direct-source baseline.
- PostGIS installed in both the source database and the InfDB FDW destination
  (the extension is required on both sides; the source table itself is not
  copied). The PostgreSQL FDW server must support the `extensions` option.
- The database user needs permission to create FDW servers, user mappings, and
  schemas, and to import foreign tables.

## Run

Run from the repository root:

```bash
uv run python scripts/fdw_pushdown_benchmark.py --help
```

List AGS codes present in the source database's `basedata.buildings`:

```bash
uv run python scripts/fdw_pushdown_benchmark.py --list-ags
```

Run five repetitions for a municipality and relation in the source database:

```bash
uv run python scripts/fdw_pushdown_benchmark.py \
  --ags 091620000000 \
  --runs 5 \
  --relation basedata.buildings
```

Available arguments:

| Argument | Description |
| --- | --- |
| `--ags AGS` | Municipality to benchmark. If omitted, the script selects the AGS with the most rows in each selected source relation. |
| `--runs N` | Repetitions per mode; defaults to `3`. |
| `--warmup N` | Unmeasured warm-up queries per mode; defaults to `1`. |
| `--relation SCHEMA.TABLE` | Spatial relation to benchmark. Repeat this option for multiple relations. If omitted, the script searches configured schemas for relations with a supported municipality key and geometry column. |
| `--direct-host HOST` | Host for the direct-source baseline; defaults to `localhost` when the FDW host is `host.docker.internal`. |
| `--skip-no-pushdown` | Skip the geometry-heavy FDW case and run only the direct-source and PostGIS-pushdown cases. |
| `--list-ags` | List AGS codes and building counts from `basedata.buildings`, then exit. |

Each source relation must have a municipality key (`gemeindeschluessel` or
`ags`) and a geometry column (`geom` or `geometry`). The corresponding foreign
relation is imported from that same source, so no local copy of the data is
required. For example:

```bash
uv run python scripts/fdw_pushdown_benchmark.py \
  --ags 09185149 \
  --relation basedata.buildings \
  --relation basedata.roads \
  --skip-no-pushdown
```

## Important: database changes

This is not a read-only benchmark. It creates FDW servers and
user mappings, sets `extensions 'postgis'` on the pushdown FDW server, and
creates uniquely named `bench_no_*` and `bench_yes_*` schemas for the two
foreign table imports. It does not import into or drop the configured
application schemas. The benchmark schemas remain after the run and can be
removed when no longer needed.

Do not run it against a shared or production database unless those schema and
server changes are acceptable. Use a disposable development database or take a
backup first. The script may skip FDW modes if the remote database is
unavailable or pushdown is unsupported; in that case, inspect the printed
warnings and benchmark results.

## Interpreting results

Compare the median seconds for each mode; lower is faster. The direct-source
case sends the query from the host, while FDW cases route it through the InfDB
server, so the source/FDW timing ratio includes that extra network hop. Use the
no-pushdown vs pushdown comparison to isolate the effect of PostGIS pushdown.
Repeated runs may benefit from database and operating-system caches, so compare
results from the same setup and treat small differences cautiously.
The script also prints each FDW plan's `Remote SQL`. The pushdown plan should
contain `ST_DWithin` and `ST_Centroid`; the no-pushdown plan should leave those
expressions out of the remote SQL. This verifies that the measured foreign
table was imported through the intended FDW server.

## Reducing network overhead

FDW adds a database hop. For the largest improvement, run the InfDB PostgreSQL
destination in the same host, region, or private network as the source. If the
application is remote, place the application, InfDB, and source on the same
private network rather than routing through a laptop or public internet path.
Use PostGIS pushdown for geometry predicates so only the aggregate result crosses
the network. The no-pushdown mode deliberately transfers geometries and is useful
as a comparison, but it is not a good production query path. A B-tree index on
the municipality column can reduce the remote row set; inspect the source
`EXPLAIN (ANALYZE, BUFFERS)` plan to confirm that it is used. Connection pooling
can reduce connection setup costs, but it will not remove the per-query network
latency.

## Provider resolver smoke test

`provider_resolver_smoke.py` checks scope-aware resolution for
`basedata.buildings` across `basedata` and `basedata_fdw`. It prints the
provider selected for each AGS, the rewritten SQL, and the returned building
counts. It fails if an AGS has no provider, the input marker remains
unresolved, or the query returns no rows for an AGS that the resolver says is
covered.

Run it from the repository root with real AGS values covered by the local or
FDW tables:

```bash
uv run python scripts/provider_resolver_smoke.py --ags 09162 09185
```

The script only runs read queries, but requires database connectivity and
select access to both provider schemas. Use values appropriate to the connected
database; the example AGS codes are illustrative.
It loads the repository-root `.env` file without overriding environment
variables already set in the shell. Ensure that `.env` contains the database
settings required by `configs/config-infdb-import.yml`. When run on the host,
it maps `SERVICES_POSTGRES_HOST=host.docker.internal` to `localhost`, since
`host.docker.internal` is the in-container address. Override the target host
explicitly with `--host`, for example:

```bash
uv run python scripts/provider_resolver_smoke.py --host localhost --ags 09162 09185
```

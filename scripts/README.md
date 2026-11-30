# FDW pushdown benchmark

## AGS-scoped staged cache

Prepare one municipality's required linear-profile inputs locally:

```bash
uv run python scripts/prepare_ags_stage.py \
  --ags 09185149 \
  --source-snapshot 2026-11 \
  --pipeline-version linear-v1 \
  --source-host localhost --source-port 54328 --source-user infdb_user --source-database infdb \
  --destination-host localhost --destination-port 54329 \
  --destination-user infdb_dest --destination-database infdb_dest
```

Use `--dry-run` to print the relation plan without modifying the destination.
The staged benchmark is:

```bash
uv run python scripts/linear_heat_density_benchmark.py \
  --ags 09185149 \
  --runs 5 \
  --warmup 1 \
  --prepare-stage \
  --output-dir benchmark-results/staged-ags
```

The runner reads the build-specific schema names from the stage manifest.
Use `--stage-force` to create an additional isolated build; otherwise it reuses
a matching materialized or validated build when one exists.

### Freshness and cleanup policy

- A new successful source import is a new stage revision. The preparer reads the
  latest import-run UUID and only reuses a build made from that same UUID. It
  checks the UUID again after copying; if an import starts or changes during the
  copy, the build is rejected. A failed or running latest import blocks staging.
- A change to staged relation selection, transformation, required columns, or
  indexes requires a new `--pipeline-version`. That version is part of the
  build identity, so a new version cannot silently reuse an older stage. Keep
  the version string stable for a given stage recipe and bump it when the recipe
  changes. A downstream calculation change with the same stage inputs requires
  workflow revalidation, but does not by itself require copying the source data
  again.
- `tools.py --use-active-stage` compares each pinned build's source revision to
  the latest source import. A mismatch is logged as stale, but the last
  validated active build remains available while its replacement is built,
  validated, and promoted. A legacy baseline has unknown original source age;
  the run logs that freshness limitation and detects successful imports made
  after baseline registration.
- Build and promotion are separate operations. A failed, partial, or merely
  materialized build never changes the active pointer. Promotion requires a
  passed validation record. If a stage process is interrupted, its `building`
  record is left for cleanup to classify after the incomplete-build grace period.

Cleanup defaults to a read-only report. It protects both the active and
immediately previous build, retains other inactive validated/materialized
builds for 30 days, and retains failed or abandoned partial builds for 24 hours.
Retired build metadata stays for audit after its physical schemas are removed.

```bash
# Review the plan; this command makes no changes.
python3 scripts/cleanup_linear_stages.py \
  --host localhost --port 54329 --user infdb_dest --database infdb_dest

# Apply the displayed policy after reviewing the plan.
python3 scripts/cleanup_linear_stages.py \
  --host localhost --port 54329 --user infdb_dest --database infdb_dest --apply
```

The apply operation prints the full plan first, then rechecks each candidate
under the same per-AGS/year/pipeline lock used by promotion before dropping its
UUID-named schemas. Retention values can be overridden with `--retention-days`
and `--incomplete-hours`.

## Source-side remote-compute extension

The prototype is read-only and intentionally limited to compact source-side
snapshot counts. It does not execute the full heat-demand profile yet.

Install the capability on the source database:

```bash
uv run python scripts/remote_compute.py \
  --install
```

Call it for one municipality:

```bash
uv run python scripts/remote_compute.py \
  --ags 09185149
```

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

For slow remote sources, `fdw_network_diagnostics.py` measures TCP connection
time, PostgreSQL round trips, source-side aggregate timings, estimated geometry
payload size, the source query plan, and visible indexes. It is read-only and
prompts for the password instead of accepting it as a command-line argument.
Example for a remote central database source:

```bash
python3 scripts/fdw_network_diagnostics.py \
  --host central-db.example.invalid \
  --port 5432 \
  --database infdb_central \
  --user infdb_fdw \
  --relation basedata.buildings \
  --ags 09185149
```

Run it on the same machine/network as the benchmark. For a comparison, repeat
from a VPN connection and a direct campus/internal network connection if available. The
diagnostic cannot prove that a PgBouncer proxy is in the path; if you have
PgBouncer admin access, connect to its `pgbouncer` admin database and inspect
`SHOW POOLS;` and `SHOW STATS;` with the service administrator.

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
### Promote and run a validated linear stage

After the stage manifest and workflow output have both passed validation, promote
that build in the same database that will serve the linear run:

```bash
python3 scripts/linear_stage_promotion.py promote \
  --ags 09185149 --simulation-year 2023 --pipeline-version linear-v3 \
  --build-id <stage-build-uuid> \
  --host localhost --port 54329 --user infdb_dest --database infdb_dest
```

The pointer is keyed by AGS, simulation year, and pipeline version. Promotion
checks the successful validation record and all manifest tables/indexes, then
updates the pointer in one transaction. To switch back to the immediately
previous build, use `rollback` with the same key. Promotion history retains each
change.

Run the linear profile with `--use-active-stage` to resolve each AGS pointer once
before workers start and pin the resulting build ID and versioned schemas into
all profile containers:

```bash
uv run python3 tools/tools.py -p linear -a 09185149 \
  --db-host localhost --db-port 54329 --db-name infdb_dest --db-user infdb_dest \
  --source-host localhost --source-port 54328 --source-user infdb_user --source-database infdb \
  --simulation-year 2023 --pipeline-version linear-v3 --use-active-stage
```

The example endpoint values are for the local two-instance experiment. In
production, provide the private DNS endpoints and service ports from the
deployment environment as described in the production FDW configuration guide.
The database must be the stage destination containing the active pointer and
versioned stage schemas. Without `--use-active-stage`, the existing schema
resolution behavior remains in effect.

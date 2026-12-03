# Munich FDW experiment: `basedata.buildings`

This guide benchmarks Munich (`09162000`) without copying its building rows into
InfDB. The source database serves the rows; FDW exposes them in InfDB; provider
coverage metadata lets InfDB choose the FDW relation for scoped requests.

> **Metadata is not a data cache.** `infdb_metadata.provider_coverage` stores
> provider schema, relation name, AGS, and update time. It does not store
> geometries or building records. A query submitted to InfDB and routed to
> `basedata_fdw` is still an FDW query to the source.

## What this experiment measures

| Measurement | Where the SQL is submitted | Where the building rows are read |
| --- | --- | --- |
| Direct source | Source PostgreSQL (`localhost:5432/postgres`) | Source PostgreSQL |
| FDW without PostGIS pushdown | InfDB (`localhost:54328/infdb`) | Source PostgreSQL; geometries are evaluated by InfDB |
| FDW with PostGIS pushdown | InfDB (`localhost:54328/infdb`) | Source PostgreSQL; predicate and count run remotely |
| Metadata-routed InfDB call | InfDB, after provider resolution | `basedata_fdw` on the source |

A physical local-table baseline is only possible if rows are stored in InfDB. The
current InfDB database has no `basedata.buildings` table, and this experiment
does not duplicate the table there. The metadata-routed call tests the local
InfDB client path, but its data query remains remote.

## 1. Start and identify both databases

The source database is the `pg17` container on port `5432`; the InfDB FDW
destination is the Compose PostgreSQL service on port `54328`.

```bash
docker ps -a --filter name=pg17
docker ps -a --filter name=infdb-demo-postgres-1
```

If `pg17` exists but is stopped, start it. Start the InfDB service from the
repository root if it is stopped:

```bash
docker start pg17
docker compose up -d postgres
```

If `pg17` no longer exists, restore the source database from its original
volume or backup before continuing. Do not create a new empty container under
the same name and assume it contains the old database. The name `pg17` is only
the Docker container name; it is not necessarily a hostname resolvable by other
containers.

Check connectivity:

```bash
psql -h localhost -p 5432 -U postgres -d postgres -c \
  "SELECT current_database(), version();"
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT current_database(), version();"
```

## 2. Confirm Munich data exists on the FDW source

Run this against the source, not InfDB:

```bash
psql -h localhost -p 5432 -U postgres -d postgres -c "
SELECT gemeindeschluessel::text AS ags, count(*) AS buildings
FROM basedata.buildings
WHERE gemeindeschluessel::text = '09162000'
GROUP BY 1;"
```

Continue only if the result has a positive count. A previous check returned
zero rows for this exact AGS on port `5432`; in that case the FDW cannot return
Munich until the rows exist in some reachable source. Uncommenting Munich in
`configs/config-infdb-import.yml` selects the import scope, but does not make the
FDW fetch data from a different location. First identify which loader/source
provides `basedata.buildings` and which database it writes to. The repository's
`.env` config shown in the import output targets InfDB on port `54328`, while
this experiment uses the source on port `5432`.

Do not run `bash infdb.sh import` merely to populate the FDW source: its log
shows it connects to port `54328` (`infdb_user`/`infdb`) and its `main.py` entry
point terminates database sessions and drops `opendata` and `tmp_bld` before
running loaders. It is a broad local import workflow, not an FDW refresh command.
Use it only if you intend to import data into that InfDB instance and have
reviewed those side effects. If you need Munich in the source at `5432`, obtain
and load the authoritative Munich dataset into that source first, without
loading a duplicate into InfDB.

Check for a differently formatted stored code if the exact query returns no
rows:

```bash
psql -h localhost -p 5432 -U postgres -d postgres -c "
SELECT gemeindeschluessel::text AS stored_ags, count(*) AS buildings
FROM basedata.buildings
WHERE regexp_replace(btrim(gemeindeschluessel::text), '^0+', '') LIKE '9162000%'
GROUP BY 1
ORDER BY 1;"
```

Use the exact stored AGS returned by that query in later commands.

## 3. Configure the FDW source and import `basedata`

In `configs/config-infdb-import.yml`, the FDW source should identify the source
database as seen **from inside the InfDB container**. The expected persistent
FDW server name is `infdb_central_server`; do not change it just to fix a
connection error. For this Docker setup, configure the reachable host as
`host.docker.internal`, not the container name `pg17`:

```yaml
fdw:
  central_db:
    host: "host.docker.internal"
    port: 5432
    db: "postgres"
    user: "postgres"
    password: "<source password>"
  schemas:
    - foreign_schema: "basedata"
      local_schema: "basedata_fdw"
```

Keep the actual local InfDB connection pointed at port `54328`. The FDW setup
creates foreign-table definitions only; it does not copy table rows. The
repository's `setup_fdw()` recreates the configured FDW schemas, so only run it
against a development InfDB where replacing `opendata_fdw`, `basedata_fdw`, and
`citydb_fdw` is acceptable. If the persistent server already exists, inspect its
options first; `CREATE SERVER IF NOT EXISTS` does not update an existing
server's host or port. A recent import attempt logged the configured endpoint
`host.docker.internal:5432/postgres`, but the connection error named `pg17`.
That indicates the existing server retained an older hostname. It is a stale
server option, not a different server name.

Verify from the InfDB database that the imported relation points to the source
and returns Munich rows:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT count(*) FROM basedata_fdw.buildings WHERE gemeindeschluessel = '09162000';"
```

The result should be positive and should match the source count for the same
predicate. If `basedata_fdw.buildings` is missing, run the repository FDW setup
for the configured development database, then repeat this check.

For this repository, the setup entry point can be run explicitly as follows
after reviewing the schema replacement warning above:

```bash
PYTHONPATH=services/infdb-import/src python3 - <<'PY'
from pyinfdb import InfDB
import infdb_fdw_setup

infdb = InfDB(
    tool_name="infdb-import",
    config_path="configs/config-infdb-import.yml",
    host="localhost",
)
try:
    infdb_fdw_setup.setup_fdw(infdb)
finally:
    infdb.stop_logger()
PY
```

Before running it, inspect the persistent server from InfDB:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT srvname, srvoptions FROM pg_foreign_server;"
```

If `infdb_central_server` still lists `pg17`, update its options to match the
current source endpoint. For example, from a `psql` connection to InfDB, when
these are the correct source values:

```sql
ALTER SERVER infdb_central_server
  OPTIONS (
    SET host 'host.docker.internal',
    SET port '5432',
    SET dbname 'postgres'
  );
```

Then retry the foreign-table count query. Alternatively, in a disposable
development database, drop the stale server and rerun setup. `DROP SERVER ...
CASCADE` can remove dependent foreign objects, so only use it when recreating
the configured FDW schemas is intended. Also confirm the source container is
running and port `5432` is published; `host.docker.internal` must resolve from
the InfDB container.

## 4. Register provider coverage metadata

Only record coverage after the preceding FDW query returns rows. Run this from
the repository root; it checks the foreign table first, then records the AGS
under the provider schema `basedata_fdw`:

```bash
python3 - <<'PY'
from pyinfdb import InfDB
from pyinfdb.provider_resolver import record_ags

ags = "09162000"
infdb = InfDB(
    tool_name="infdb-import",
    config_path="configs/config-infdb-import.yml",
    host="localhost",
)
try:
    with infdb.connect() as db:
        rows = db.execute_query(
            "SELECT count(*) FROM basedata_fdw.buildings "
            "WHERE gemeindeschluessel = %s;",
            (ags,),
        )
        count = int(rows[0][0])
        if count == 0:
            raise RuntimeError(f"No FDW buildings found for AGS {ags}")
        record_ags("basedata_fdw", "buildings", [ags], db)
        print(f"Recorded coverage: basedata_fdw.buildings covers {ags} ({count} rows)")
finally:
    infdb.stop_logger()
PY
```

Confirm the metadata row exists:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c "
SELECT provider_schema, relation_name, ags, updated_at
FROM infdb_metadata.provider_coverage
WHERE provider_schema = 'basedata_fdw'
  AND relation_name = 'buildings'
  AND ags = '09162000';"
```

## 5. Verify metadata-based provider selection

The resolver smoke test asks InfDB to resolve `basedata.buildings` across the
local and FDW providers. It should report `basedata_fdw` for Munich and return
the same positive building count:

```bash
python3 scripts/provider_resolver_smoke.py --host localhost --ags 09162000
```

If a local `basedata.buildings` table also contains Munich, local schema
priority means the resolver may select `basedata` instead. In this setup that
relation is absent, so the FDW provider should be selected.

## 6. Benchmark direct, no-pushdown, and pushdown queries

Run the dedicated benchmark from the repository root:

```bash
python3 scripts/fdw_pushdown_benchmark.py \
  --ags 09162000 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings
```

Check all of the following before interpreting timings:

- All three result counts are positive and equal.
- The no-pushdown `Remote SQL` includes the AGS filter but omits
  `ST_DWithin`/`ST_Centroid`.
- The pushdown `Remote SQL` includes `ST_DWithin`, `ST_Centroid`, and `COUNT(*)`.
- The medians are computed after warm-up; compare repeated runs because cache
  state and network latency vary.

The benchmark creates uniquely named FDW servers and `bench_*` schemas on
InfDB and leaves them after the run. The persistent metadata entry is separate
and refers to `basedata_fdw.buildings`; the benchmark's temporary schemas do
not replace it.

## 7. Measure the metadata-routed InfDB query

The provider resolver smoke test validates routing but is not a timing tool. To
time the query path after provider selection, use the same query through
`InfDB._format_sql` and time its execution on the local InfDB connection:

```bash
python3 - <<'PY'
import statistics
import time
from pyinfdb import InfDB

ags = "09162000"
infdb = InfDB(
    tool_name="infdb-import",
    config_path="configs/config-infdb-import.yml",
    host="localhost",
)
try:
    with infdb.connect() as db:
        params = {
            "input_schemas": ["basedata", "basedata_fdw"],
            "scope": {"ags": [ags]},
        }
        sql = db._format_sql(
            """SELECT COUNT(*)
               FROM {input_schema}.buildings
               WHERE gemeindeschluessel = %s
                 AND ST_DWithin(geom, ST_Centroid(geom), 1)""",
            params,
        )
        print("Resolved query relation:", sql.split("FROM", 1)[1].split()[0])
        for _ in range(2):
            db.execute_query(sql, (ags,))
        samples = []
        count = None
        for _ in range(10):
            start = time.perf_counter()
            count = db.execute_query(sql, (ags,))[0][0]
            samples.append(time.perf_counter() - start)
        print(f"Count: {count}; median seconds: {statistics.median(samples):.6f}")
        print("Samples:", samples)
finally:
    infdb.stop_logger()
PY
```

This last measurement is a local **InfDB request** routed by metadata, but its
rows still come from the FDW source. It should match the FDW pushdown path if
`basedata_fdw` is attached to a server with `extensions 'postgis'`. A true
physical local-table comparison would require storing a second copy of the
building rows in InfDB; it is intentionally excluded here.

## 8. Run the benchmark against a remote central database

To use a remote central source (`infdb_central@central-db.example.invalid`) instead of the
local `pg17` source, keep InfDB running locally on port `54328` and change only
the FDW source settings. The benchmark's direct query connects to the same
remote endpoint from the host; its FDW queries connect to that endpoint from
the InfDB container.

First verify the remote source interactively. `psql` will prompt for the
password, so it is not placed in shell history:

```bash
psql -h central-db.example.invalid -p 5432 -U infdb_fdw -d infdb_central -c \
  "SELECT current_database(), version();"
```

Check that the relation and AGS exist on the remote source:

```bash
psql -h central-db.example.invalid -p 5432 -U infdb_fdw -d infdb_central -c "
SELECT gemeindeschluessel::text AS ags, count(*) AS buildings
FROM basedata.buildings
WHERE gemeindeschluessel::text = '09185149'
GROUP BY 1;"
```

If the exact value returns no rows, list the stored representation:

```bash
psql -h central-db.example.invalid -p 5432 -U infdb_fdw -d infdb_central -c "
SELECT gemeindeschluessel::text AS stored_ags, count(*) AS buildings
FROM basedata.buildings
WHERE regexp_replace(btrim(gemeindeschluessel::text), '^0+', '') = '9185149'
GROUP BY 1
ORDER BY 1;"
```

In `configs/config-infdb-import.yml`, set the FDW source to the supplied
remote database credentials:

```yaml
fdw:
  central_db:
    host: "central-db.example.invalid"
    port: 5432
    db: "infdb_central"
    user: "infdb_fdw"
    password: "<the supplied remote password>"
  schemas:
    - foreign_schema: "basedata"
      local_schema: "basedata_fdw"
```

Keep the local InfDB connection in `.env` pointed at `localhost:54328`. Do not
run `bash infdb.sh import` for this benchmark: that command is a broad importer
workflow and normally targets the local InfDB database, while the benchmark
creates isolated temporary foreign schemas itself. Do not commit the remote
password in the YAML file; make a private backup of the config, restore it
after the run, or use an ignored local configuration workflow.

Check that the benchmark can reach both sides before running the full workload:

```bash
python3 scripts/fdw_pushdown_benchmark.py \
  --list-ags \
  --direct-host central-db.example.invalid
```

Then run the old AGS with warm-up iterations:

```bash
python3 scripts/fdw_pushdown_benchmark.py \
  --direct-host central-db.example.invalid \
  --ags 09185149 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings
```

The expected first lines are:

```text
Direct source: central-db.example.invalid:5432/infdb_central
FDW source configured as: central-db.example.invalid:5432/infdb_central
```

The script creates unique temporary FDW servers and `bench_*` schemas inside
local InfDB, so it does not copy the remote building table. A successful run
must show equal positive counts for `source_direct`, `fdw_no_pushdown`, and
`fdw_pushdown`. If pushdown is skipped, check that PostGIS is installed in the
remote database and that the local PostgreSQL FDW server supports the
`extensions` option.

### Diagnose slow results on a remote endpoint

Before changing network or database configuration, run the read-only diagnostic
script against the same remote endpoint:

```bash
python3 scripts/fdw_network_diagnostics.py \
  --host central-db.example.invalid \
  --port 5432 \
  --database infdb_central \
  --user infdb_fdw \
  --relation basedata.buildings \
  --ags 09185149
```

It prompts for the password. Run it from each network location you want to
compare (for example, ordinary internet and campus VPN), preferably at similar
times and several times. Compare TCP setup, repeated `SELECT 1`, direct source
aggregate, geometry payload estimate, and the query plan. High TCP time points
toward name resolution, routing, VPN, or proxy connection setup. A slow `SELECT
1` despite a quick TCP handshake points to database/proxy round-trip latency or
server load. Fast source aggregates combined with slow FDW runs suggest the
extra path from local InfDB to the remote source and/or geometry transfer.

The endpoint alone cannot prove PgBouncer is in the path. If its admin console
is available, ask the service administrator to inspect `SHOW POOLS;` and `SHOW
STATS;` while the diagnostic/benchmark runs. PostgreSQL `EXPLAIN ANALYZE` time
does not include sending query result rows to the client, so compare the source
plan with end-to-end client timings. PostgreSQL also documents
`postgres_fdw`'s `fetch_size` option (default 100 rows), but for this benchmark
the pushdown path returns a single aggregate row; changing fetch size is mainly
relevant to row-returning queries and does not remove network round-trip latency.

On macOS, you can also inspect the route to the source endpoint:

```bash
traceroute -P TCP -p 5432 central-db.example.invalid
```

Hops may be hidden by firewalls, so an incomplete trace is not proof that the
route is broken. Compare runs from the same laptop with VPN disconnected and
connected, then compare with a host deployed near the database if available.
Use the same AGS, relation, query, run count, and warm-up in every comparison.

### Actions based on the measurements

- High TCP connect latency: ask the network/database administrator to verify
  DNS resolution, routing, firewall/NAT, and the path to `central-db.example.invalid:5432`.
  If the endpoint is behind PgBouncer, compare against the PostgreSQL backend
  endpoint from an authorized host, or ask the administrator to check pool wait
  time in `SHOW POOLS`/`SHOW STATS` during the run.
- Low direct `SELECT 1` latency but high FDW pushdown latency: measure the route
  from the InfDB host/container to `central-db.example.invalid`, because the Python direct
  baseline and the FDW request originate from different places. The durable fix
  is to run InfDB in the same region/private network as the source or obtain a
  lower-latency private route. A VPN change only helps if it changes that route.
- High source aggregate execution time: inspect the source plan for sequential
  scans, stale estimates, or expensive geometry work. Ask the source owner to
  review AGS and spatial indexes and run `ANALYZE` if authorized; do not change
  a shared/managed source database without its owner's approval.
- Fast aggregate but slow no-pushdown FDW: this is expected when geometries
  cross the network. Keep `--skip-no-pushdown` for routine runs and use pushdown
  for the application workload.
- High PgBouncer queue/wait time: the service administrator can review pool
  sizing, saturation, and transaction/statement pooling mode. PgBouncer's
  transaction pooling assigns a backend connection for a transaction and
  returns it to the pool at transaction end; it does not shorten the physical
  network path.

# Two local InfDB instances with FDW

This guide creates a local control experiment with two independent PostgreSQL
containers:

```text
Instance A: source data
localhost:54328/infdb
        ▲
        │ postgres_fdw from the second container
        │
Instance B: FDW destination
localhost:54329/infdb_dest
```

Instance A owns the real tables. Instance B contains PostGIS, `postgres_fdw`,
and foreign-table definitions that read Instance A. The building rows are not
copied into Instance B. This removes the remote Internet/VPN/PgBouncer path from
the experiment while preserving the FDW hop.

## 1. Decide which instance is the source

This guide assumes the existing InfDB on port `54328` is the source. Verify it:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT current_database(), version();"

psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT count(*) FROM basedata.buildings WHERE gemeindeschluessel = '09185149';"
```

If the source does not contain `basedata.buildings`, restore a complete schema
and data dump into Instance A first. Do not restore the dump into the FDW
destination if the goal is to measure remote access without a second data copy.

If the source data currently lives on a remote central server (`central-db.example.invalid:5432`), first verify the
remote relation:

```bash
psql -h central-db.example.invalid -p 5432 -U infdb_fdw -d infdb_central -c \
  "SELECT count(*) FROM basedata.buildings WHERE gemeindeschluessel = '09185149';"
```

Then create a compressed dump of the complete `basedata` schema and restore it
into the local source on port `54328`:

```bash
pg_dump \
  -h central-db.example.invalid -p 5432 \
  -U infdb_fdw -d infdb_central \
  --format=custom \
  --schema=basedata \
  --file=/tmp/infdb-central-basedata.dump

pg_restore \
  -h localhost -p 54328 \
  -U infdb_user -d infdb \
  --no-owner \
  --clean --if-exists \
  /tmp/infdb-central-basedata.dump
```

The dump command prompts for the remote password and the restore command
prompts for the local password. The `basedata` schema dump includes schema,
data, indexes, and owned sequences, avoiding the incomplete-table-restore
problem that can occur with a data-only or partial dump. The `--clean` option
is safe here only because port `54328` is being used as a disposable source;
remove it if that database contains objects you need to preserve.

If disk space is tight, stream a plain SQL dump instead of creating the custom
archive file (the command still transfers the complete schema and data):

```bash
pg_dump \
  -h central-db.example.invalid -p 5432 \
  -U infdb_fdw -d infdb_central \
  --format=plain --no-owner --schema=basedata \
| psql -h localhost -p 54328 -U infdb_user -d infdb
```

Run the local verification again before creating the second instance:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT count(*) FROM basedata.buildings WHERE gemeindeschluessel = '09185149';"
```

### Alternative: stage the table through a temporary FDW

If `pg_dump` or `pg_restore` cannot work through the remote database endpoint, use a
temporary foreign table on the local source. This transfers only the Munich
rows and avoids copying the large `bld2ts` and other `basedata` tables.

Run the following commands against the local source on port `54328`:

```sql
CREATE EXTENSION IF NOT EXISTS postgres_fdw;
CREATE SCHEMA IF NOT EXISTS staging_fdw;

DROP SERVER IF EXISTS remote_central_staging CASCADE;
CREATE SERVER remote_central_staging
  FOREIGN DATA WRAPPER postgres_fdw
  OPTIONS (
    host 'central-db.example.invalid',
    port '5432',
    dbname 'infdb_central'
  );

CREATE USER MAPPING FOR infdb_user
  SERVER remote_central_staging
  OPTIONS (
    user 'infdb_fdw',
    password '<remote password>'
  );

IMPORT FOREIGN SCHEMA basedata
  LIMIT TO (buildings)
  FROM SERVER remote_central_staging
  INTO staging_fdw;

DROP SCHEMA IF EXISTS basedata CASCADE;
CREATE SCHEMA basedata;

CREATE TABLE basedata.buildings AS
SELECT *
FROM staging_fdw.buildings
WHERE gemeindeschluessel = '09185149';

CREATE INDEX buildings_ags_idx
  ON basedata.buildings (gemeindeschluessel);
CREATE INDEX buildings_geom_idx
  ON basedata.buildings USING gist (geom);
ANALYZE basedata.buildings;
```

This creates a local benchmark source containing only Munich buildings. It is a
physical copy by design, but it is much smaller than the complete `basedata`
schema. Verify it:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT count(*) FROM basedata.buildings WHERE gemeindeschluessel = '09185149';"
```

After verification, remove the temporary staging objects:

```sql
DROP SCHEMA staging_fdw CASCADE;
DROP SERVER remote_central_staging CASCADE;
```

The `CREATE TABLE AS` copy does not preserve primary keys, defaults, triggers,
or all source constraints. Those are unnecessary for this read-only benchmark;
add them only if the experiment requires them. Never commit the remote password
used in the user mapping.

For a custom-format dump:

```bash
pg_restore \
  -h localhost -p 54328 \
  -U infdb_user -d infdb \
  --no-owner \
  /path/to/complete-source.dump
```

For a plain SQL dump:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb \
  -f /path/to/complete-source.sql
```

Use a complete dump containing schema, data, indexes, and sequences. A partial
table-only dump can fail later when sequence state is restored.

## 2. Create an isolated destination configuration

Do not reuse the source volume. Create a private environment file outside the
repository so its credentials are not committed:

```bash
cat > /tmp/infdb-second.env <<'EOF'
COMPOSE_PROFILES=db
BASE_NAME=infdb-second
SERVICES_POSTGRES_DB=infdb_dest
SERVICES_POSTGRES_USER=infdb_dest
SERVICES_POSTGRES_PASSWORD=infdb_dest_password
SERVICES_POSTGRES_HOST=host.docker.internal
SERVICES_POSTGRES_EXPOSED_PORT=54329
SERVICES_POSTGRES_EPSG=25832
PGBOUNCER_BACKEND_USER=infdb_user
PGBOUNCER_BACKEND_PASSWORD=infdb
EOF
```

The important isolation settings are:

- `BASE_NAME=infdb-second`: creates a different named PostgreSQL volume.
- `SERVICES_POSTGRES_EXPOSED_PORT=54329`: avoids the source port.
- A different database/user: makes accidental cross-connections obvious.

The database Compose file expects an external import-data volume. If it does
not already exist, create the empty shared volume once:

```bash
docker volume inspect infdb-import-data
```

If that command reports that the volume is missing:

```bash
docker volume create infdb-import-data
```

## 3. Start the second PostgreSQL/InfDB container

Create a small Compose wrapper that includes the repository database service
and gives it a separate Docker network:

```bash
cat > compose.infdb-second.yml <<'YAML'
include:
  - path: services/infdb-db/compose.yml

networks:
  infdb_network:
    name: infdb-second_network
    driver: bridge
YAML
```

Start the destination:

```bash
docker compose \
  --env-file /tmp/infdb-second.env \
  -f compose.infdb-second.yml \
  -p infdb-second \
  up -d --build postgres
```

Check the two containers and the ports:

```bash
docker ps --format 'table {{.Names}}\t{{.Ports}}'
psql -h localhost -p 54329 -U infdb_dest -d infdb_dest -c \
  "SELECT current_database(), version();"
```

Create the extensions in the destination if they are not already present:

```bash
psql -h localhost -p 54329 -U infdb_dest -d infdb_dest -c \
  "CREATE EXTENSION IF NOT EXISTS postgis; CREATE EXTENSION IF NOT EXISTS postgres_fdw;"
```

Instance B should not contain a local `basedata.buildings` table at this point.
It will contain a foreign table pointing at Instance A.

## 4. Configure the FDW source

Temporarily set the `fdw.central_db` section in
`configs/config-infdb-import.yml` to the source Instance A:

```yaml
fdw:
  central_db:
    host: "host.docker.internal"
    port: 54328
    db: "infdb"
    user: "infdb_user"
    password: "infdb"
  schemas:
    - foreign_schema: "basedata"
      local_schema: "basedata_fdw"
```

From inside the destination container, `localhost` means the destination
container itself. `host.docker.internal:54328` reaches the source through its
published host port on macOS Docker Desktop.

## 5. Set up persistent foreign tables (optional)

The benchmark script creates temporary foreign schemas automatically, so this
step is optional for benchmarking. Run it if you also want a persistent
`basedata_fdw` schema for normal InfDB queries and metadata routing.

The shell environment overrides below point `InfDB` at Instance B while the
YAML FDW settings point the foreign server at Instance A:

```bash
SERVICES_POSTGRES_HOST=localhost \
SERVICES_POSTGRES_EXPOSED_PORT=54329 \
SERVICES_POSTGRES_DB=infdb_dest \
SERVICES_POSTGRES_USER=infdb_dest \
SERVICES_POSTGRES_PASSWORD=infdb_dest_password \
PYTHONPATH=services/infdb-import/src \
python3 - <<'PY'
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

The setup recreates configured FDW schemas. Run it only against the disposable
destination, not against a database containing application schemas you need.
Verify the result:

```bash
psql -h localhost -p 54329 -U infdb_dest -d infdb_dest -c \
  "SELECT count(*) FROM basedata_fdw.buildings WHERE gemeindeschluessel = '09185149';"
```

## 6. Test the two connections independently

Source connection:

```bash
psql -h localhost -p 54328 -U infdb_user -d infdb -c \
  "SELECT count(*) FROM basedata.buildings WHERE gemeindeschluessel = '09185149';"
```

Destination connection:

```bash
psql -h localhost -p 54329 -U infdb_dest -d infdb_dest -c \
  "SELECT count(*) FROM basedata_fdw.buildings WHERE gemeindeschluessel = '09185149';"
```

The counts must match. The second query reads from Instance A through FDW.

## 7. Run the benchmark against the local pair

The benchmark reads the FDW source settings from the YAML file and reads the
local destination settings from environment variables. Use `--direct-host
localhost` because the direct source is published on the host at port `54328`:

```bash
SERVICES_POSTGRES_HOST=localhost \
SERVICES_POSTGRES_EXPOSED_PORT=54329 \
SERVICES_POSTGRES_EPSG=25832 \
SERVICES_POSTGRES_DB=infdb_dest \
SERVICES_POSTGRES_USER=infdb_dest \
SERVICES_POSTGRES_PASSWORD=infdb_dest_password \
python3 scripts/fdw_pushdown_benchmark.py \
  --direct-host localhost \
  --ags 09185149 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings
```

For a quicker pushdown-only run:

```bash
SERVICES_POSTGRES_HOST=localhost \
SERVICES_POSTGRES_EXPOSED_PORT=54329 \
SERVICES_POSTGRES_EPSG=25832 \
SERVICES_POSTGRES_DB=infdb_dest \
SERVICES_POSTGRES_USER=infdb_dest \
SERVICES_POSTGRES_PASSWORD=infdb_dest_password \
python3 scripts/fdw_pushdown_benchmark.py \
  --direct-host localhost \
  --ags 09185149 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings \
  --skip-no-pushdown
```

The comparison is now:

| Mode | Path |
| --- | --- |
| Direct source | Host → `localhost:54328` |
| FDW pushdown | Host → destination `localhost:54329` → `host.docker.internal:54328` → source |
| FDW no pushdown | Same FDW path, with geometry transfer and local evaluation |

### Observed local benchmark (2026-10-29)

The run used AGS `09185149`, relation `basedata.buildings`, 10 measured runs,
and 2 warm-up runs. The source was `localhost:54328/infdb` and the FDW
destination was `localhost:54329/infdb_dest`. Both modes returned `13940`
matching rows.

| Mode | Median | Relative to direct |
| --- | ---: | ---: |
| Direct source | 0.0231 s | 1.00x |
| FDW without pushdown | 0.1393 s | 6.04x |
| FDW with PostGIS pushdown | 0.0250 s | 1.08x |

The pushdown-only run produced a direct median of `0.0227 s` and an FDW
pushdown median of `0.0251 s` (`1.11x`). Small differences between repeated
runs are expected on a local machine. The no-pushdown case transfers matching
geometries to the destination and evaluates the spatial predicate there, so it
is slower even without an Internet connection.

This is the local control baseline for the remote central-database experiment.
Compared with the earlier remote results (approximately `3.4x` with pushdown
and `95x` without pushdown), it shows how much of the remote overhead comes
from the network or proxy path.

### PgBouncer comparison (2026-11-04)

The first local run below used direct FDW access from the destination to source
port `54328`:

| Mode | Direct FDW baseline |
| --- | ---: |
| Direct source | 0.0264 s |
| FDW without pushdown | 0.1276 s (4.84x) |
| FDW with pushdown | 0.0251 s (0.95x) |

After PgBouncer was started on the private Docker network and the FDW server
was changed to `pgbouncer:6432`, three successful runs produced:

| Mode | Run 1 | Run 2 | Run 3 | Mean median |
| --- | ---: | ---: | ---: | ---: |
| Direct source | 0.0233 s | 0.0230 s | 0.0229 s | 0.0231 s |
| FDW without pushdown | 0.1292 s | 0.1260 s | 0.1259 s | 0.1270 s |
| FDW with pushdown | 0.0259 s | 0.0255 s | 0.0253 s | 0.0256 s |

The PgBouncer runs therefore measured approximately `1.11x` direct runtime for
pushdown and `5.47x` for no-pushdown. Relative to the direct-FDW baseline, the
pushdown median changed by about `+2%` and no-pushdown by about `-1%`, which is
within normal run-to-run variation for this local experiment. The result does
not show a meaningful single-query speedup from PgBouncer. It does confirm
that the large no-pushdown cost comes from transferring geometry and evaluating
the predicate locally, while pushdown returns one aggregate row and remains
close to direct execution.

The initial `no such service: pgbouncer` messages occurred before the service
definition was present in the Compose wrapper. The later log confirms
PgBouncer 1.25.2 was listening on port `6432`, and `pg_isready` confirmed the
destination could reach it. Two earlier benchmark attempts also omitted
`SERVICES_POSTGRES_EPSG`; those were setup failures and are excluded from the
timing comparison.

If the script reports `fdw_cfg ... NoneType` before printing connection
details, ensure that `fdw:` is directly under `infdb-import:` in
`configs/config-infdb-import.yml`, at the same indentation level as `hosts:`.
The `compinit ... _brew_services` message is an unrelated zsh completion
warning.

With PgBouncer stopped and FDW configured directly to port `54328`, there is
no Internet, VPN, or PgBouncer in the path. The remaining FDW overhead is
local Docker networking, PostgreSQL FDW planning/execution, and the extra
database hop.

## 8. Add local PgBouncer to the experiment

The Compose wrapper defines a PgBouncer service on the destination's private
Docker network. It connects to source Instance A through
`host.docker.internal:54328`. It has no published host port, and its
`auth_type=any` setting is suitable only for this isolated experiment network;
do not expose this service to a host or external network. Its database entry
uses the source's configured user and password.

Start it alongside the destination:

```bash
docker compose \
  --env-file /tmp/infdb-second.env \
  -f compose.infdb-second.yml \
  -p infdb-second \
  up -d postgres pgbouncer
```

Check its log and connectivity from the destination container:

```bash
docker compose \
  --env-file /tmp/infdb-second.env \
  -f compose.infdb-second.yml \
  -p infdb-second \
  logs --tail 50 pgbouncer

docker exec infdb-second-postgres-1 \
  pg_isready -h pgbouncer -p 6432 -U infdb_user -d infdb
```

Change `fdw.central_db.host` and `.port` in
`configs/config-infdb-import.yml` so FDW connects through the pooler. Keep the
FDW user and password equal to the source credentials:

```yaml
fdw:
  central_db:
    host: "pgbouncer"
    port: 6432
    db: "infdb"
    user: "infdb_user"
    password: "infdb"
```

`pgbouncer` resolves to the service on the shared Docker network from the
destination container. The benchmark process on macOS should still connect
directly to source PostgreSQL on port `54328`. Use `--direct-port` so the
direct baseline stays on PostgreSQL while FDW uses PgBouncer:

```bash
SERVICES_POSTGRES_HOST=localhost \
SERVICES_POSTGRES_EXPOSED_PORT=54329 \
SERVICES_POSTGRES_EPSG=25832 \
SERVICES_POSTGRES_DB=infdb_dest \
SERVICES_POSTGRES_USER=infdb_dest \
SERVICES_POSTGRES_PASSWORD=infdb_dest_password \
python3 scripts/fdw_pushdown_benchmark.py \
  --direct-host localhost \
  --direct-port 54328 \
  --ags 09185149 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings
```

The direct path is host → source PostgreSQL. The FDW path is destination
PostgreSQL → PgBouncer → source PostgreSQL. Compare with the local baseline
where FDW connects directly to port `54328` to measure the pooler's added
latency. A sequential benchmark does not saturate the pool, so this measures
proxy and connection reuse overhead, not queueing under load. PgBouncer can
reduce backend connection setup and concurrency pressure; it does not make an
individual spatial aggregate execute faster. The Compose service starts in
`session` mode for compatibility. Test transaction mode separately after
session mode works.

To return to the direct FDW baseline, set the FDW host back to
`host.docker.internal` and port to `54328`. Stop PgBouncer with:

```bash
docker compose \
  --env-file /tmp/infdb-second.env \
  -f compose.infdb-second.yml \
  -p infdb-second \
  stop pgbouncer
```

## 9. Optional metadata routing

After the foreign count is positive, record coverage in the destination's
metadata database using the existing `record_ags` procedure from the Munich
experiment guide. The metadata row should identify:

```text
provider_schema = basedata_fdw
relation_name   = buildings
ags             = 09185149
```

Metadata records coverage only. It does not copy the building rows into
Instance B.

## 10. Keep the experiment reproducible

For each run record:

- source port and destination port;
- source and destination PostgreSQL versions;
- AGS and relation;
- whether no-pushdown was enabled;
- run count and warm-up count;
- result counts;
- median and individual samples.

Run direct and FDW cases with the same source data and cache state. Do not
compare a warmed source run with a cold destination run without recording that
condition.

## 11. Stop and clean up safely

Stop only the second instance and preserve its data volume:

```bash
docker compose \
  --env-file /tmp/infdb-second.env \
  -f compose.infdb-second.yml \
  -p infdb-second \
  down
```

To remove the disposable destination volume after the experiment, first confirm
the volume name:

```bash
docker volume ls | grep infdb-second
```

Then remove only the destination volume, never the source volume. Do not use
`docker compose down -v` against the source project unless you intentionally
want to delete its data.

## Troubleshooting

- **Port 54329 is refused:** check `docker ps` and the destination Compose logs.
- **FDW cannot resolve `host.docker.internal`:** this name is supported by Docker
  Desktop on macOS. On Linux, add a host-gateway mapping or use a shared Docker
  network and the source container's service name.
- **Foreign table is missing:** verify `postgres_fdw` is enabled in Instance B,
  the source credentials work from the destination network, and rerun the
  optional persistent setup.
- **Counts differ:** compare the exact source predicate and AGS representation;
  do not record metadata until the source and foreign counts agree.
- **Pushdown is unavailable:** verify PostGIS exists in both databases and that
  the destination PostgreSQL version supports the `postgres_fdw` `extensions`
  option.

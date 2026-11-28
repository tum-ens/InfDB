# FDW integration report for InfDB

## Executive summary

InfDB now supports reading provider data through PostgreSQL Foreign Data
Wrapper (FDW) without copying the provider table into the local database. The
experiment used `basedata.buildings`, AGS `09185149`, and two local PostgreSQL
instances:

```text
Source:      localhost:54328/infdb
Destination: localhost:54329/infdb_dest
```

The destination contains a foreign table, not a second physical copy of the
building geometries. A metadata row records which provider schema covers the
AGS, allowing InfDB to select the FDW relation for scoped requests.

## Why FDW

FDW gives the application a PostgreSQL table-like interface to data owned by a
different PostgreSQL database. The query is issued against the local
destination, while PostgreSQL can execute eligible filters and PostGIS
expressions on the source. This supports on-demand access and avoids the
storage and synchronization cost of importing the complete provider dataset.

The key design choice is to push computation to the source. A no-pushdown
query transfers geometry rows to the destination and evaluates the spatial
predicate locally. A pushdown query asks the source to evaluate the spatial
predicate and return only the aggregate result.

## Integration architecture

```text
InfDB request with AGS 09185149
              |
              v
Metadata: basedata_fdw / buildings covers AGS
              |
              v
Destination PostgreSQL :54329
  basedata_fdw.buildings  (foreign table)
              |
              | postgres_fdw
              v
Source PostgreSQL :54328
  basedata.buildings      (physical table and PostGIS indexes)
```

For the optional pooler experiment:

```text
Destination PostgreSQL -> PgBouncer :6432 -> Source PostgreSQL :54328
```

## Implementation steps

### 1. Prepare the source

The source database contains the physical `basedata.buildings` table, PostGIS,
and the AGS index:

```sql
CREATE INDEX IF NOT EXISTS buildings_ags_idx
  ON basedata.buildings (gemeindeschluessel);
ANALYZE basedata.buildings;
```

### 2. Prepare the destination

The destination enables the required extensions:

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgres_fdw;
```

It then creates a server, credentials, and a foreign schema:

```sql
CREATE SERVER local_source
  FOREIGN DATA WRAPPER postgres_fdw
  OPTIONS (host 'host.docker.internal', port '54328', dbname 'infdb');

CREATE USER MAPPING FOR infdb_dest
  SERVER local_source
  OPTIONS (user 'infdb_user', password 'infdb');

CREATE SCHEMA basedata_fdw;

IMPORT FOREIGN SCHEMA basedata
  LIMIT TO (buildings)
  FROM SERVER local_source
  INTO basedata_fdw;
```

The foreign table is verified against the source:

```sql
SELECT count(*)
FROM basedata_fdw.buildings
WHERE gemeindeschluessel = '09185149';
```

Both source and foreign queries returned `13970` rows.

### 3. Register provider coverage

The metadata mechanism records coverage rather than data. The relevant entry
is:

```text
provider_schema = basedata_fdw
relation_name   = buildings
ags             = 09185149
```

This lets the provider resolver choose `basedata_fdw.buildings` for the scoped
request. The metadata table does not contain the building geometries.

### 4. Benchmark the three execution modes

The benchmark script creates temporary FDW servers and schemas for each run:

```bash
python3 scripts/fdw_pushdown_benchmark.py \
  --direct-host localhost \
  --direct-port 54328 \
  --ags 09185149 \
  --runs 10 \
  --warmup 2 \
  --relation basedata.buildings
```

It measures:

1. Direct source execution.
2. FDW without PostGIS pushdown.
3. FDW with PostGIS pushdown.

## Results

### Direct FDW baseline

Before PgBouncer was active, the successful local run measured:

| Mode | Median | Relative to direct |
| --- | ---: | ---: |
| Direct source | 0.0264 s | 1.00x |
| FDW without pushdown | 0.1276 s | 4.84x |
| FDW with pushdown | 0.0251 s | 0.95x |

### FDW through PgBouncer

Three successful runs used PgBouncer 1.25.2 on the private Docker network:

| Mode | Run 1 | Run 2 | Run 3 | Mean median |
| --- | ---: | ---: | ---: | ---: |
| Direct source | 0.0233 s | 0.0230 s | 0.0229 s | 0.0231 s |
| FDW without pushdown | 0.1292 s | 0.1260 s | 0.1259 s | 0.1270 s |
| FDW with pushdown | 0.0259 s | 0.0255 s | 0.0253 s | 0.0256 s |

The pushdown ratio was `1.11x` in all three PgBouncer runs. The no-pushdown
ratios were `5.54x`, `5.47x`, and `5.50x`. The PgBouncer comparison changed the
pushdown median by roughly `+2%` and the no-pushdown median by roughly `-1%`.
Those changes are too small to claim a performance improvement; they are
consistent with normal local variation.

The result that matters is the execution shape:

- Pushdown returns one aggregate row and stays close to direct execution.
- No-pushdown transfers matching geometries and is about 5–6 times slower.
- A local PgBouncer does not accelerate an individual spatial query. Its value
  is connection reuse and controlled concurrency under many simultaneous
  clients.

The remote `need.energy:5060` experiment had approximately `3.4x` pushdown and
`95x` no-pushdown overhead. The local control experiment therefore isolates
the network, forwarding, and pooler effects from the FDW query shape itself.

## What PgBouncer is and why it was tested

PgBouncer is a lightweight PostgreSQL connection pooler. Clients connect to
PgBouncer, and PgBouncer maintains a smaller reusable set of backend
connections to PostgreSQL. In this experiment it sits between the destination
database, which opens the FDW connection, and the source database.

The remote service may have PgBouncer or another forwarding layer in front of
PostgreSQL. Running one locally provides a controlled comparison:

- direct FDW → source PostgreSQL;
- FDW → local PgBouncer → source PostgreSQL.

This tests whether a pooler alone explains the remote latency. The local result
does not show a meaningful single-query difference. It also does not reproduce
remote Internet latency, VPN routing, firewall traversal, or a saturated
pool. Those require a network-controlled or concurrent-load experiment.

## Lessons and limitations

- FDW is most useful when predicates and spatial calculations are pushed to the
  source.
- Metadata describes coverage and routing; it is not a cache or a data copy.
- The direct baseline and FDW query must use the same AGS, relation, warm-up,
  and run count.
- Initial setup failures (`SERVICES_POSTGRES_EPSG` missing and the temporary
  missing Compose service) were excluded from timing results.
- The benchmark is sequential. A separate concurrent benchmark is needed to
  evaluate pool saturation, queue time, and connection-limit behavior.
- Credentials belong in ignored local environment files or secret management,
  not committed YAML or slide material.

## Suggested slide sequence

1. **Problem:** avoid copying large provider datasets while retaining one
   InfDB query interface.
2. **Architecture:** source table, destination foreign table, and metadata
   routing.
3. **FDW setup:** extensions, server, user mapping, and imported schema.
4. **Pushdown:** compare source-side aggregate with geometry transfer.
5. **Local control experiment:** ports `54328` and `54329` remove Internet and
   VPN variables.
6. **PgBouncer experiment:** destination → PgBouncer → source.
7. **Results:** pushdown about `1.1x`; no-pushdown about `5.5x` locally.
8. **Remote comparison:** approximately `3.4x` pushdown and `95x`
   no-pushdown through the remote endpoint.
9. **Conclusion:** keep FDW and push down spatial work; treat PgBouncer as a
   concurrency and connection-management component, not a query accelerator.

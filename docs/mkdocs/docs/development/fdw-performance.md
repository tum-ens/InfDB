# FDW performance

A local InfDB can read the base data of a central InfDB through PostgreSQL's
[`postgres_fdw`](https://www.postgresql.org/docs/17/postgres-fdw.html) instead of importing it
(`infdb-import.fdw` in `configs/config-infdb-import.yml`). This page shows what that costs in
run time and network transfer compared to a local copy, and which server options matter.

## Summary

Measured on 2026-11-16 with real InfDB building data and emulated network conditions
(details below):

- **Transfer volume decides.** Reading one whole municipality (Neuburg, 22 830 buildings) moves
  about 72 MB. That takes 0.8 s at 1 Gbit/s, 6.2 s at 100 Mbit/s and 30.5 s over a remote link
  (20 Mbit/s), against 0.06 to 0.11 s from a local table. The time follows data volume divided by
  bandwidth.
- **Without `extensions 'postgis'` a spatial filter is evaluated locally.** In the two tested
  queries without any other filter on the buildings, the whole table was transferred (635 MB). With
  the option, the central server filters: a 2 km box moves 3.4 MB and takes 0.12 s instead of 12.4 s at
  1 Gbit/s; over the remote link 1.8 s instead of a timeout after 240 s.
- **`fetch_size 10000` saves round trips.** With 3 ms round-trip time and 1 Gbit/s it roughly
  halves the time of bulk reads (factor 0.47 to 0.61). When bandwidth is the limit, it saves 13 to
  20 % on large transfers (8 to 11 % for the small 2 km box). For queries with many small result
  rows it is the larger lever: buildings inside a municipal boundary take 0.16 s instead of 1.1 s
  (factor 0.12 to 0.16).
- **Joins with local tables run locally.** In the tested join of a local grid with the remote
  buildings of one municipality, all buildings of that municipality were transferred, whatever the
  options.
- **A local copy pays off from about the second read.** Importing Neuburg (copy, spatial index,
  statistics) costs about as much as one FDW read of it: break-even at 1.0 to 1.3 reads on all
  three network profiles, so the copy is ahead from the second whole read on; without network
  delay from the fourth.

Recommended starting point (now the default of `infdb_fdw_setup.py`): FDW with
`extensions 'postgis'` and `fetch_size '10000'` for targeted queries; a local copy per municipality
for tools that read whole municipalities more than once. This is based on SQL queries, not on
complete tool runs; before fixing it per tool, measure a real tool run and the update frequency
of the central data.

## Configuration

```yaml
infdb-import:
    fdw:
        status: active
        central_db:
            host: "central-host"
            port: 5432
            db: "infdb"
            user: "infdb_reader"
            password: ""  # empty: read FDW_CENTRAL_DB_PASSWORD from .env
        server_options:
            extensions: "postgis"
            fetch_size: "10000"
        foreign_schema: "opendata"
        local_schema: "opendata_fdw"
        read_only: true
```

- `server_options` are passed to the foreign server as they are. Without the block,
  `extensions 'postgis'` and `fetch_size '10000'` apply. An empty block (`server_options: {}`)
  sets no extra options.
- `extensions 'postgis'` tells the planner that PostGIS functions and operators may be evaluated
  on the central server. PostGIS must be installed on both sides, ideally in the same version.
- Running the import again after a change of host, port, database, server options, user or
  password updates the existing server and user mapping (`ALTER SERVER … OPTIONS (SET …)`).
  `extensions` and `fetch_size` are removed from an existing server when `server_options`
  leaves them out; other options set on the server by hand are kept.
- `FDW_CENTRAL_DB_PASSWORD` keeps the password out of the YAML file. A read-only role on the
  central database is recommended.

## Measurement

### Setup

- Two PostgreSQL 17 / PostGIS 3.5 containers (source = central InfDB, target = local InfDB),
  2 CPUs each, on an Apple Silicon laptop with Docker. Data: `opendata.building_view`
  (210 560 LoD2 buildings with 3D geometry), `opendata.grid_cells` and `opendata.bkg_vg5000_gem`
  from the InfDB demo database, present in both containers.
- Variants on the target: `local` (the same tables in the target), and four foreign servers:
  `def` (postgres_fdw defaults, as on develop before `server_options`), `fetch`
  (`fetch_size '10000'`), `gis` (`extensions 'postgis'`), `gisfetch` (both).
- Network profiles with `tc netem` (the round-trip time is split over both directions; the
  bandwidth limit applies from source to target, the direction of the query results):

| Profile | RTT | Bandwidth | Stands for |
| --- | --- | --- | --- |
| none | 0 | unlimited | Docker network |
| lan1g | 3 ms | 1 Gbit/s | fast local network |
| lan100 | 3 ms | 100 Mbit/s | slow local network |
| wan | 20 ms | 20 Mbit/s | remote access, e.g. over a VPN |

- Per profile one warm-up round and 3 measured rounds (5 without network shaping); the order of
  all case/variant pairs is shuffled in every round. A pair that hits the statement timeout
  (240 s) is not repeated. Before measuring, every variant was checked to return the same rows as
  the local table (count and hash).
- Time: psql `\timing` in the target container, i.e. planning, execution, the transfer from the
  source and the transfer of the result to psql over the local socket (output discarded). The last
  part is the same for all variants. Every attempt is a new psql session, so the FDW connection to
  the source is opened within the timed statement; start of psql and the local connection are not
  timed. The import time covers `CREATE TABLE AS`, the index and `ANALYZE`, not the preceding
  `DROP`.
- Caches were not controlled: the profiles ran in the order none, lan1g, lan100, wan, after row
  checks and `EXPLAIN ANALYZE`, so the data was in memory on both sides. MB: bytes received on the target's network interface per
  attempt, including protocol overhead.

### Results

Median of the measured rounds. Spread = (max − min) / median: with network shaping at most 6.4 %
(lan1g), 3.9 % (lan100) and 3.1 % (wan) for the FDW cells; without shaping up to 62 %, so the
`none` column only shows the order of magnitude. Local times vary more, with the load of the laptop.
MB = bytes received on the target's interface per attempt with `gisfetch` (including protocol
overhead); it differs by at most 2 % between the profiles.
| Case | Variant | none | lan1g | lan100 | wan | MB |
| --- | --- | --- | --- | --- | --- | --- |
| Neuburg, whole municipality | local | 58 ms | 58 ms | 60 ms | 113 ms | |
| | def | 0.20 s | 1.5 s | 7.2 s | 35.4 s | |
| | gisfetch | 0.19 s | 0.82 s | 6.2 s | 30.5 s | 72 |
| Oberhausen, whole municipality (153 865 buildings) | local | 0.33 s | 0.32 s | 0.36 s | – | |
| | def | 1.1 s | 9.5 s | 46.8 s | – | |
| | gisfetch | 1.1 s | 4.7 s | 39.8 s | – | 464 |
| 2 km box (spatial filter only) | local | 10 ms | 10 ms | 10 ms | 15 ms | |
| | def | 1.0 s | 12.4 s | 62.1 s | timeout | 635 |
| | gis | 24 ms | 0.16 s | 0.41 s | 2.1 s | |
| | gisfetch | 24 ms | 0.12 s | 0.37 s | 1.8 s | 3.4 |
| Local 100 m grid × remote buildings of Neuburg | local | 0.46 s | 0.41 s | 0.41 s | 0.76 s | |
| | def | 0.60 s | 2.0 s | 8.1 s | 36.2 s | |
| | gisfetch | 0.61 s | 1.2 s | 6.5 s | 30.7 s | 71 |
| Buildings inside the Neuburg boundary (both tables remote) | local | 81 ms | 75 ms | 83 ms | 130 ms | |
| | def | 1.1 s | 12.5 s | 62.5 s | timeout | 635 |
| | gis | 0.10 s | 1.1 s | 1.2 s | 6.2 s | |
| | gisfetch | 95 ms | 0.16 s | 0.18 s | 0.72 s | 0.4 |
| Import Neuburg as local copy (copy, GiST index, ANALYZE) | local | 0.17 s | 0.14 s | 0.15 s | 0.23 s | |
| | def | 0.40 s | 1.7 s | 7.7 s | 36.7 s | |
| | gisfetch | 0.39 s | 0.97 s | 6.5 s | 31.6 s | 74 |

Oberhausen was left out of the wan profile (over 3 minutes per attempt; it scales like Neuburg).
All numbers per variant, the `fetch_size` ratios and the break-even table come from
`python3 summarize.py results-2026-11-16.jsonl`.

**Break-even of a local copy** = import time / (FDW read − local read) for Neuburg with
`gisfetch`: 3.0 reads (none), 1.3 (lan1g), 1.1 (lan100), 1.0 (wan). The local read uses the full
local table. In a spot check after the run (not in the raw data), reading the imported copy was
about 10 % faster; with that, the break-even drops by 4 % without network delay and by less than
1 % on the network profiles.

### Limits

- Laptop with Docker and an emulated network without packet loss or jitter (netem reported no
  drops). Absolute times are indicative. One run per profile in a fixed profile order: small
  spread within a profile does not rule out systematic differences between profiles.
- Other work ran on the laptop and was not logged. It shows in the local times of the wan profile
  (113 ms instead of 58 ms for Neuburg); the FDW times there are dominated by the transfer.
- Single SQL queries, not complete tool runs (basedata-buildings, basedata-ways, PyLovo). Updating
  a local copy when the central data changes is not part of the measurement.
- The profiles are assumptions for typical connections, not measurements against the production
  server.

## Reproduce

The scripts are in [`scripts/fdw_benchmark`](https://github.com/tum-ens/InfDB/tree/develop/scripts/fdw_benchmark);
`run.sh` runs the measurement documented here, and `results-2026-11-16.jsonl` holds the raw data
(every attempt, row checks and `EXPLAIN ANALYZE` plans). The documented run used `bench.py` as
added in commit `018271b4`; later changes (process timeout, abort on row differences, network
reset) do not change what is measured.

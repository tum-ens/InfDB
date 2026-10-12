---
icon: material/cloud-download
---

# infdb-import :material-cloud-download:

The **infdb-import** service facilitates the ingestion of external data into the InfDB platform. It automates the process of importing various open data formats, ensuring that new datasets are properly structured and integrated into the core database for immediate use.
![infdb-import Overview](infdb-import.png)

## Architecture
The specialized microservice interacts directly with the InfDB database. It leverages containerization to ensure consistent deployment and operation across different environments. The service can be configured to connect to various data sources, retrieve datasets, and transform them into the required format for storage in the database.

![Data Modell](import-data-modell.png)

## Supported Data Formats and Sources
The infdb-import supports a wide range of data formats and sources, including but not limited to:

- CSV files
- GeoJSON
- Shapefiles
- APIs from open data portals
- Remote databases

## Configuration

The configuration of the infdb-import service is controlled via environment variables:

```bash title=".env"
# ==============================================================================
# SERVICE ACTIVATION
# ==============================================================================
# Select profiles to activate
COMPOSE_PROFILES=...,opendata,...  # (1)

# ==============================================================================
# DATA IMPORTER AND LOADER (infdb-import)
# ==============================================================================
# Profile: opendata
# Path to the yaml configuration file for the infdb-import "configs/config-infdb-import.yml"
```

1.  **Activate service**: The `opendata` profile must be included in the list to activate the infdb-import service.

### YAML Configuration

The imported opendata sources are configured in a YAML file (default: `configs/config-infdb-import.yml`). This file controls which datasets are downloaded and processed.

Available data sources include (for North Rhine-Westphalia and Bavaria):

- Building data (LOD2)
- Statistical data (Zensus 2022, 2011)
- Building topology (TABULA)
- Weather and time series data (Openmeteo)
- Administrative areas (BKG)
- Postcodes (OpenStreetMap)
- Power and gas units (Marktstammdatenregister via open-MaStR)

Example configuration structure:

```yaml title="configs/config-infdb-import.yml"
infdb-import:
    name: "project_name"
    scope:
        - "09162000"  # Municipality Key (AGS)
    config-infdb: "config-infdb.yml"
    
    # Database Connection (uses defaults if None)
    hosts:
        postgres:
            user: None
            password: None
            db: None
            host: None
            exposed_port: None
            epsg: None 
            
    sources:
        zensus_2022:
            status: active
            save_local: not-active
            datasets:
                - name: Bevoelkerungszahl
                  status: active
                  table_name: bevoelkerungszahl
                  year: 2022
                  url: https://www.destatis.de/static/DE/zensus/gitterdaten/Zensus2022_Bevoelkerungszahl.zip
```

### Marktstammdatenregister (MaStR)

The `openmastr` loader uses [open-MaStR](https://github.com/OpenEnergyPlatform/open-MaStR),
pinned to version 1.0.0. SQLAlchemy is constrained to the 2.0 series because
the service's GeoAlchemy2 0.17.1 SQLite DDL hooks are incompatible with SQLAlchemy 2.1.
It is **inactive by default**. Enable it in
`configs/config-infdb-import.yml`:

```yaml
infdb-import:
    scope:
        - "09185149"  # AGS; state/district prefixes such as "09%" also work
    sources:
        openmastr:
            status: active
            schema: opendata
            prefix: mastr
            path:
                base: "{infdb-import/path/opendata}/openmastr/"
            date: today  # or a quoted snapshot date, e.g. "20261003"
            chunksize: 10000
            technologies: [solar, wind, biomass, hydro, combustion, storage]
```

BKG administrative data (`opendata.bkg_vg5000_gem`) must be available to resolve
the configured scope into exact municipality AGS values. An empty scope or a
missing BKG table fails the loader before any download. Older configurations
without an `openmastr` section skip this source.

The package downloads the selected technologies **nationwide**, using the BNetzA
bulk export; scope filtering happens afterwards during import, not during download.
This can require substantial disk space and time. Downloads, SQLite staging,
package configuration and package logs are stored under `path.base` in the data
volume. XML parsing runs serially within the existing importer worker. Local
snapshot files are reused by open-MaStR where possible, but each active import
refreshes the selected target tables. The requested date (including `today`) must
be available: the loader rejects open-MaStR's previous-day fallback before it can
download or cache misdated data. ZIP manifests must contain every selected unit
table; a missing XML table fails the worker before any target table is replaced.
A present XML table with no scoped units can still produce an empty target table.

Validated downloads use `path.base/strict-snapshots/`. Earlier caches outside that
directory are retained but not reused because their filenames cannot prove the
snapshot date. The first run after this change downloads the selected data again.
Do not copy legacy ZIP files into the new directory.

Only unit tables are copied to InfDB. The example creates
`opendata.mastr_einheitensolar`, `mastr_einheitenwind`, `mastr_einheitenbiomasse`,
`mastr_einheitenwasser`, `mastr_einheitenverbrennung` and `mastr_einheitenstromspeicher`.
Additional supported technology keys are `gsgk`, `nuclear`, `gas` (three unit tables:
`einheitengaserzeuger`, `einheitengasspeicher`, `einheitengasverbraucher`) and
`electricity_consumer` (`einheitenstromverbraucher`). Market actors, grids, EEG/KWK
supplement tables and deleted-unit tables are not copied.

Original unit attributes are retained with lowercase column names. Catalog IDs
are decoded by open-MaStR. `gemeindeschluessel` is stored as an eight-character
string with its leading zero. Units outside the resolved AGS set, or without a
valid AGS, are excluded. Filtering uses AGS membership rather than polygon clipping:
units with a valid selected AGS are retained even when their coordinates are hidden,
missing, invalid or inconsistent with municipality boundaries.
Valid WGS84 longitude/latitude pairs produce a `geom` point in the configured
database EPSG; missing or invalid coordinates produce SQL NULL geometry.
All registration/operating statuses are retained; this is not an active-capacity summary.

Import applies the AGS filter in SQLite before transferring rows to pandas.
It reads matching rows in `chunksize` batches and replaces all selected
target tables in one PostgreSQL transaction, retaining source numeric/date types
even when a scoped table is empty. Tables for deselected technologies are not
removed by this loader. Package errors, including XML errors that open-MaStR only
logs, fail the worker with exit code 1. This conservative check also rejects a
download that logged an error before falling back to bundled XSD documentation.
The importer reports worker results using
its existing conventions. The importer's existing schema cleanup still applies.

Data source: Bundesnetzagentur, Marktstammdatenregister;
[Datenlizenz Deutschland – Namensnennung 2.0](https://www.govdata.de/dl-de/by-2-0).
The open-MaStR package is licensed under AGPL-3.0-or-later.

Offline tests (no PostgreSQL, downloads or Docker; set `PYTHONPATH` to the local package):

```bash
PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
PYTHONPATH=src/infdb_package python -m unittest discover -s services/infdb-import/tests -v
```

## Data Storage
The downloaded and processed raw data files are stored in a dedicated volume within the Docker environment (`infdb-import-data`). This ensures persistence between runs while allowing easy removal without enhanced privileges.

The volume is declared `external`: `./infdb.sh start` and `./infdb.sh import` create it if it does not exist, and `./infdb.sh remove` never deletes it, so removing one installation keeps the download cache of all others. To delete the import data, stop every installation that uses the volume and run `docker volume rm infdb-import-data` (or the name set in `IMPORT_DATA_VOLUME`). Stacks started without `infdb.sh` (the `infdb-http` service, dev containers) need the volume to exist; the import dev container creates it in its `initializeCommand`.

!!! warning "Parallel imports"
    Several installations can read the shared volume at the same time. Running `./infdb.sh import` in two installations at the same time is not safe yet: downloads, unpacked files and LoD2 tiles use fixed paths in the volume, so concurrent imports can overwrite or remove each other's files. Run imports that share a volume one after another, or give an installation its own volume via `IMPORT_DATA_VOLUME`.

By default, all installations on the same host share this volume and therefore its download cache. To give an installation its own cache, set `IMPORT_DATA_VOLUME` in `.env` to a unique name (for example `infdb-demo-import-data`).

!!! note "OpenStreetMap on ARM hosts (e.g. Apple Silicon)"
    The OSM source starts the [pgosm-flex](https://github.com/rustprooflabs/pgosm-flex) container via the host Docker daemon. pgosm-flex only publishes `linux/amd64` images, so on ARM hosts it runs under amd64 emulation, which is noticeably slower. Docker Desktop provides this emulation by default (enable "Use Rosetta for x86_64/amd64 emulation" for better speed); on native Linux ARM hosts, register it once with `docker run --privileged --rm tonistiigi/binfmt --install amd64`.

### Open-Meteo request budgets

The free archive endpoint uses weighted calls: locations, the inclusive date range and the
number of hourly variables all contribute. The importer observes 600 calls per minute,
5,000 per hour and 10,000 per day with rolling windows. These are the
[published free-tier limits](https://open-meteo.com/en/pricing); the weight follows the
[server's calculation](https://github.com/open-meteo/open-meteo/blob/main/Sources/App/Helper/Writer/ForecastApiResult.swift).
Large location batches are reduced to fit the minute budget. A single location that
already exceeds that budget requires a shorter configured period or fewer variables.
Waiting for quota appears in the import log and can take hours or days for large scopes.

For example, a full 365-day year with one variable costs about 2.61 calls per location.
Two thousand locations therefore exceed the hourly budget even though they fit in only
20 HTTP requests. Five years and three variables cost substantially more.

Only actual network attempts consume the importer's local budget. Existing cached
responses remain free; connection retries and HTTP 429/500/502/503/504 retries reserve
quota again. Retry-After is honored, including HTTP dates. Without that header, HTTP 429
waits one minute, one hour or one day according to the server's error reason. After five
retries, failures propagate to the importer.

These counters belong to one sequential import process. Other applications or import
containers sharing the same public IP, and usage before a process restart, are not known
locally and can still cause HTTP 429. Run Open-Meteo imports sequentially. The existing
`.cache.sqlite` remains in the import working directory; this change does not relocate
it into the shared data volume or add resumable database updates.

### Census 2022 tables and migration

Census 2022 uses one table per category and year in the configured schema:
`{prefix}_2022_{category}`, for example `opendata.zensus_2022_bevoelkerungszahl`.
The `resolution` column contains `100m`, `1km`, or `10km`; grid columns are named
`gitter_id`, `x_mp`, and `y_mp`. Category attributes, configured numeric types,
point geometry, SRID, and scope clipping are retained. Query a specific resolution:

```sql
SELECT gitter_id, einwohner, geom
FROM opendata.zensus_2022_bevoelkerungszahl
WHERE resolution = '100m';
```

The previous names, such as `zensus_2022_100m_bevoelkerungszahl`, are compatibility
views filtered to one resolution. They expose the previous column names
(`gitter_id_100m`, `x_mp_100m`, `y_mp_100m`) without a `resolution` column.
Existing relations retain their column order and types, and existing table-level
SELECT grants (including grant options) are copied to the replacement views.
Other custom privileges, ownership, comments, triggers, and constraints on legacy
tables are not migrated; record and review these before migration. The views are
intended for existing readers; new consumers should query the unified tables.

The importer first builds private COPY outputs, then publishes each category in
one transaction. Reimporting replaces only successfully loaded resolutions.
Missing CSVs or resolutions omitted from the configuration retain existing data;
on first import their compatibility views are empty. Remaining legacy tables for
that category are migrated even if their resolution is omitted from the import.
Resolution-specific additional attributes become nullable columns in the unified
table. Incompatible attribute types cause a rollback instead of implicit conversion.
Census 2011 behavior is unchanged.

To migrate existing Census 2022 data **without downloading or rerunning the full
importer**, use the following from `services/infdb-import` in the host checkout,
in its configured Python environment, with `configs/config-infdb-import.yml`
prepared at the repository root. Back up the data and record dependent view
definitions first. The
full `main.py` drops the `opendata` schema for development and is unsuitable for
an in-place migration. Pause API schema watchers during migration and Census
imports: the pygeoapi watcher automatically creates views for geometry sources,
including the short-lived private COPY tables. Those dependencies would block
their cleanup. Resume the watchers after publication and cleanup finish.

```python
from pyinfdb import InfDB
from src.census_tables import publish_category

infdb = InfDB(tool_name="infdb-import", config_path="../../configs/config-infdb-import.yml")
try:
    config = infdb.get_config_value([infdb.get_toolname(), "sources", "zensus_2022"])
    for dataset in config["datasets"]:
        if dataset["year"] == 2022:
            publish_category(infdb, config["schema"], config["prefix"],
                             2022, dataset["table_name"], {})
finally:
    infdb.stop_logger()
```

Migration is atomic per category, not across all categories, and is safe to rerun.
It uses `DROP TABLE ... RESTRICT`: dependent SQL views or materialized views stop
that category's migration and leave its data intact. In a maintenance window,
explicitly remove and later recreate those dependents. In particular, create the
grid-cell materialized views from work item #67 **after** this migration, using the
compatibility views or unified tables with explicit resolution filters. After
subsequent imports, refresh the materialized views to pick up the new data.
Regenerate metadata exports and reload API schema caches after migration. Existing
FDW mappings using the old column names remain usable through the compatibility
views; import the remote schema again to expose the new unified tables.

### Census grid-cell views

After each successful census table import, the loader creates and refreshes a
materialized view named `<table_name>_cells` in the same schema, for example
`opendata.zensus_2022_100m_bevoelkerungszahl_cells`. Each view keeps all CSV
attributes (including grid IDs and midpoint coordinates) and exposes a single
`geom` polygon column with a GiST index. The original tables retain their point
geometry for existing consumers. Categories and resolutions remain separate.

Cell edges measure 100, 1000 or 10000 metres in the source LAEA grid (EPSG:3035).
The loader builds each square around `x_mp_<resolution>` / `y_mp_<resolution>`
before transforming it to the database EPSG resolved from `SERVICES_POSTGRES_EPSG`
or the YAML `hosts.postgres.epsg` override. It does not buffer the transformed
point. Views contain only rows retained by the existing midpoint-based scope
filter; cell polygons are not clipped at the scope boundary.

After editing data in an existing source table, refresh the corresponding view:

```sql
REFRESH MATERIALIZED VIEW opendata.zensus_2022_100m_bevoelkerungszahl_cells;
```

Repeat for each affected table. Refresh requires the view owner and blocks
reads of that view; `CONCURRENTLY` is not supported because no unique row key
is assumed across all census categories. Reimporting replaces the source table
with `DROP TABLE ... CASCADE`, so its view is recreated and populated automatically.
Repeated view setup uses `IF NOT EXISTS` for the view and index, then refreshes
the data. It does not migrate an existing view definition after schema or EPSG
changes; use a reimport for those changes.


## DWD hourly station observations

`sources.dwd-cdc` imports public [DWD CDC hourly air temperature](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/air_temperature/historical/)
and optionally [global radiation](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/solar/).
It is independent of `sources.dwd`, the existing authenticated NEED-cloud GeoPackage
importer mentioned in #84. The cloud source remains active in the template; CDC
is inactive by default. Existing local configurations keep their explicitly
configured activation status. An active cloud import fails if the GeoPackage
contains no layers.

Copy the `dwd-cdc` block from `configs/config-infdb-import.yml.template` into your
import configuration and set `status: active`. Select `station_ids` explicitly from
the [temperature station list](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/air_temperature/historical/TU_Stundenwerte_Beschreibung_Stationen.txt)
or [radiation station list](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/solar/ST_Stundenwerte_Beschreibung_Stationen.txt).
Every selected station must provide every selected variable in the requested period;
otherwise the loader fails before replacing tables. Station IDs should be quoted
to preserve leading zeroes. Selection uses station IDs, rather than municipality
scope or nearest-station interpolation, and requires no BKG tables.

`timing.start_time` is inclusive and `timing.end_time` exclusive. Dates and naive
timestamps mean UTC; timestamps with an offset are converted to UTC. For the whole
year 2023 use `2023-01-01` to `2024-01-01`. Temperature uses quality-checked
`historical` archives only; `recent` archives are deliberately excluded to avoid
overlapping versions. Downloads are refreshed each run and removed afterwards
from a temporary directory under the configured base path (maximum 40 MiB per
download, 128 MiB per product member).

With the default schema and prefix, the loader creates:

| Table | Content |
| --- | --- |
| `opendata.dwd_cdc_ts_metadata` | Station ID/name/height, variable, unit, archive URL, latest station point in EPSG:4326 |
| `opendata.dwd_cdc_ts_data` | Metadata ID, original UTC reference time, value, DWD quality level |

The data table uses the same TimescaleDB hypertable configuration as Open-Meteo;
PostGIS and TimescaleDB are required. Series are parsed one at a time and staged
as temporary CSV files before DB writes. Only the current series stays in memory;
COPY reads from a file on disk rather than a complete CSV buffer in memory.
Temporary archives and CSV files need disk space under the configured base path
and are removed on success or failure. Both tables are replaced together in one
transaction. COPY or SQL failures roll
back and make the loader process fail. Reruns replace the configured period,
without merging it into an earlier import. Metadata IDs can change on replacement.
The importer's existing startup schema reset still applies; this transaction does
not undo that earlier reset.

`temperature_2m` preserves `TT_TU` in °C. `global_radiation` preserves `FG_LBERG`
as an hourly energy sum in **J/cm²**, rather than converting it to W/m². Radiation
reference timestamps may have nonzero UTC minutes; they are kept, without rounding
or substituting `MESS_DATUM_WOZ` (true local solar time). DWD `-999` and empty
values become SQL NULL. Quality levels (`QN_9` / `QN_592`) are retained, without
imposing a new quality threshold. Missing hours are not interpolated. Coordinates
describe the latest station location, rather than reconstructing relocations.

These observations support historical weather validation and temperature-based
heat calculations. TRY data would support standard design-year simulations, but
requires a separate contract for synthetic years, scenarios and spatial assignment;
the [Project TRY grids](https://opendata.dwd.de/climate_environment/CDC/help/landing_pages/doi_landingpage_TRY_Basis_v001.html)
are input data for TRY development and are not interchangeable with a typical year.
RO-Heat and building-basedata currently use Open-Meteo relations explicitly, so
enabling DWD does not switch their weather source. OGC API Records publication and
NEED-platform registration from #84 remain separate tasks; the source URL and
spatial metadata here provide provenance, not a published catalog record.

Attribution: Deutscher Wetterdienst (DWD), Climate Data Center, CC BY 4.0. See the
[temperature dataset description](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/air_temperature/DESCRIPTION_obsgermany_climate_hourly_air_temperature_en.pdf)
and [radiation dataset description](https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly/solar/DESCRIPTION_obsgermany_climate_hourly_solar_en.pdf)
for quality codes, station history and reuse conditions.

Offline verification (stdlib only, synthetic ZIP fixtures in the platform temporary directory):

```bash
PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
  python3.12 -m unittest discover -s tests/unit -p test_dwd_cdc.py -v
```


## Local imports together with FDW

FDW setup and active local loaders run in the same workflow. Local relations stay
in their source schemas; foreign relations stay in separate provider schemas
(normally `opendata_fdw`, optionally `basedata_fdw` and `citydb_fdw`). No FDW-only
relation is automatically exposed in a local source schema.
Consumers call `InfdbClient.prepare_source_views()` with logical
relation names and concrete eight-digit municipality AGS codes. The returned
input schema is `pg_temp` in FDW mode. Read its views on the **same connection**;
other connections and simultaneous municipality jobs have independent views.
Without FDW resolver metadata the original input schema is returned unchanged.

Configure confirmed coverage under `infdb-import.fdw.resolver.relations`.
An existing table, a successful process exit, or one row cannot prove completeness:
some loaders catch errors internally. Keep `local_coverage: []` until the local
dataset is verified complete for the listed municipalities. Confirm foreign
coverage too; the Bavaria example below is not an assumption about any server.
Coverage accepts AGS/SQL LIKE patterns (`09185149`, `09%`, `09_…`) and `*` for
confirmed global coverage. Requests use exact AGS; importer scope patterns are
first expanded using the globally complete BKG administrative boundaries.

```yaml
# Under infdb-import.fdw; only examples of verified provider declarations:
resolver:
    priority: [local, fdw]  # earlier wins; default is local first
    relations:
        scope:
            global: true  # operational municipality list for tools.py
            local_coverage: ["*"]
            fdw_coverage: ["*"]
        bkg_vg5000_gem:
            global: true
            scope_column: ags
            local_coverage: ["*"]  # only if the full BKG import is confirmed
            fdw_coverage: ["*"]    # only if remote BKG is globally complete
        building_view: &municipal_buildings
            scope_column: gemeindeschluessel
            local_coverage: ["09185149"]  # verified local municipality A
            fdw_coverage: ["09%"]         # verified remote Bavaria
        building_surface: *municipal_buildings
        grid_cells:
            geometry_column: geom
            keys: [id]  # stable grid IDs, not database-local feature IDs
            local_coverage: ["09185149"]
            fdw_coverage: ["09%"]
        basemap_verkehrslinie:
            geometry_column: geom
            scope_buffer_m: 500  # candidate roads for the buffered Ways filter (#108)
            local_coverage: []  # confirm coverage of the buffered area before enabling
            fdw_coverage: ["09%"]
        openmeteo_ts_metadata: &weather
            group: weather
            local_coverage: ["09185149"]
            fdw_coverage: ["09%"]
            id_columns: [id]
            scope_reference:
                relation: bkg_vg5000_gem
                column: grid_id
                reference_column: id
        openmeteo_ts_data:
            <<: *weather
            id_columns: [ts_metadata_id]
            scope_reference:
                relation: openmeteo_ts_metadata
                column: ts_metadata_id
                reference_column: id
        tabula_type_elements: &tabula
            global: true
            group: tabula
            local_coverage: ["*"]
            fdw_coverage: ["*"]
        tabula_layers: *tabula
        tabula_materials: *tabula
```

Declare all overlapping/foreign-only inputs needed by a tool, including its
census, postcode and basemap relations. Census geometry can use `geom` with the
natural coordinate keys, e.g. `[x_mp_100m, y_mp_100m]`. Spatial merging requires
stable keys shared by providers; a raw `ogc_fid` is generally unsuitable.
Sole local relations remain accessible without a rule. Unknown overlapping or
foreign-only coverage fails with the logical relation name before tool SQL runs.
`local_ready: false` or `fdw_ready: false` explicitly disables a provider.

Spatial rules can set `scope_buffer_m` (finite, nonnegative; default 0). Both
readiness and the view buffer municipality boundaries in metric EPSG:3035 before
transforming them to the source SRID. Set it at least as large as the consumer's
candidate search radius; with #108's default Ways boundary buffer, use 500 m.
Confirmed coverage must include that buffered area. A later tool filter cannot
recover candidates already removed by a narrower resolver scope.

For each requested municipality the resolver chooses the first confirmed,
present, nonempty provider. A uses local data; B outside local coverage uses FDW;
an A/B request combines both with `UNION ALL` and regional filters. Local scope
coverage wins as a whole, rather than filling individual missing objects from
FDW inside a municipality declared complete. Spatial rows can cross boundaries;
equal stable keys from a lower-priority provider are suppressed. Global data
comes from one provider. Named columns/types must agree when combining providers.
Fully local requests neither query foreign data for readiness nor include a
foreign relation in the view, avoiding unnecessary remote execution.

Groups are selected together, including readiness checks of every member.
Open-Meteo metadata/data must share a group and declare the shown `id_columns`:
raw IDs must be positive integers. Foreign metadata IDs and their time-series
references become negative; local IDs stay positive. This also makes persisted
`basedata.bld2ts` unambiguous across municipality runs. Rebuild basedata mappings
and downstream results when adopting this access path or changing provider choice;
old mappings contain unqualified positive foreign IDs. BKG `id` must match the
boundary ID dataset used to create each provider's weather `grid_id`.

Successful FDW setup publishes credential-free resolver metadata in
`public.infdb_source_config`. A subsequent import with FDW disabled removes it.
This is the resolver seam for #169: that future dependency mechanism can publish
confirmed coverage/readiness instead of manual declarations and schedule loaders.
This change adds no dependency scheduler or temporal-completeness inference.
The independent `sources.fdw` activation-key fix
must also be applied so the template's top-level `fdw.status` enables setup.

### Importing basedata and CityDB providers (#171)

The default still imports **only opendata**. Opt in to further remote schemas:

```yaml
# Under infdb-import.fdw, alongside central_db and resolver:
foreign_schemas:
    - foreign_schema: opendata
      local_schema: opendata_fdw
    - foreign_schema: basedata
      local_schema: basedata_fdw
    - foreign_schema: citydb
      local_schema: citydb_fdw
extensions: []
```

Each entry runs its own `IMPORT FOREIGN SCHEMA` on the same central server,
then receives the configured read permissions. Targets must be dedicated FDW
schemas: setup drops and recreates them. Source/target mappings must be unique;
local `opendata`, `basedata`, `citydb`, `citydb_pkg`, `public`,
`information_schema` and `pg_*` targets are rejected.
Schema names use lowercase SQL identifiers of at most 63 bytes.
For a differently named remote schema, add `source_schema: basedata` (or the
appropriate logical local schema). Without `foreign_schemas`, the legacy
`foreign_schema`/`local_schema` pair remains supported as the opendata provider.
An explicitly empty list is rejected. Setup publishes metadata only after every
import succeeds. Extension/server/mapping setup, schema replacement, grants and
metadata publication share one transaction. A failure rolls back the whole setup,
preserving the previously working providers, mapping and resolver metadata.

Bare resolver rule names still mean opendata. Use qualified names for other
schemas, e.g. `basedata.buildings`, `basedata.bld2ts`, `citydb.feature`.
Within a `scope_reference`, a bare parent name means the current relation's
logical schema; qualify cross-schema parents explicitly. Groups can span schemas
and select the same local/foreign instance for every group member per AGS.
Opendata TEMP views retain their bare names for compatibility. Other logical
schemas use qualified names inside `pg_temp`, e.g. `"basedata.objects"`, so
same-named inputs can coexist on one connection. Names exceeding PostgreSQL's
63-byte limit retain a readable prefix plus a deterministic hash.
The returned value for these schemas is a `SourceSchema` handle. Pass it unchanged
in `format_params` to the client SQL/pandas methods; these expand
`{input_schema}.relation` and dynamic table placeholders to the correct TEMP name.
For direct queries use `source_table(handle, "relation")` from
`pyinfdb.source_resolution`, rather than converting the handle to a plain string.
Repeated provider changes keep a stable view column order, even when the physical
schemas order their columns differently.

RO-Heat now resolves `buildings`, `building_surface_area` and `bld2ts` from its
configured input schema. It reads precomputed foreign surface areas directly;
running the buildings-basedata tool again is unnecessary for these reads.
`buildings-to-street` also resolves configured basedata inputs through this API.
Result tables remain in the configured local output schemas.

Foreign `bld2ts` IDs must refer to positive Open-Meteo IDs **in the same central
database**. Declare their `id_columns: [ts_metadata_id]` and group them with both
weather relations. This requirement also applies to custom logical basedata
schemas such as `regional_basedata`; qualify their mapping rule accordingly.
This prevents local weather with an equal raw ID being used
for a foreign mapping. For a consistent precomputed heat-input bundle, merge the
following rules with verified BKG and Tabula rules from the earlier example:

```yaml
# Entries under resolver.relations; coverage is illustrative, not pre-confirmed.
basedata.buildings: &heat_inputs
    group: heat_inputs
    scope_column: gemeindeschluessel
    local_coverage: []
    fdw_coverage: ["09%"]
basedata.building_surface_area: *heat_inputs
basedata.bld2ts:
    <<: *heat_inputs
    scope_column: null
    id_columns: [ts_metadata_id]
    scope_reference:
        relation: buildings
        column: bld_objectid
        reference_column: objectid
openmeteo_ts_metadata:
    <<: *heat_inputs
    scope_column: null
    id_columns: [id]
    scope_reference:
        relation: bkg_vg5000_gem
        column: grid_id
        reference_column: id
openmeteo_ts_data:
    <<: *heat_inputs
    scope_column: null
    id_columns: [ts_metadata_id]
    scope_reference:
        relation: openmeteo_ts_metadata
        column: ts_metadata_id
        reference_column: id
```

Local basedata already computed from foreign weather retains its negative IDs
on the original #175 path. Do not declare that local mapping as a wholly local
heat-input bundle. A central `bld2ts` that already references another FDW instance
is not supported by the two-provider namespace; provide a mapping against that
central database's own weather before declaring foreign coverage.
The persistent RO-Heat `debug_demand` view continues to join local basedata.
Its creation is skipped when `basedata.buildings` is absent; heat results still
work for remote-only inputs. It does not report foreign-only buildings.

The buildings-basedata surface calculation resolves CityDB `feature` and
`property` on its SQL connection. They must share a provider group with positive
raw feature IDs; declare `id_columns: [id]` for feature and include `feature_id`
for property. The surface join uses the stable GML `objectid`, then the consistently
namespaced feature/property IDs. Scope these reads through the provider's
exported opendata surfaces (declare `building_surface` coverage too):

```yaml
# Entries under resolver.relations:
citydb.feature: &surface_properties
    group: surface_properties
    local_coverage: []
    fdw_coverage: ["09%"]
    id_columns: [id]
    scope_reference:
        relation: opendata.building_surface
        column: objectid
        reference_column: surface_gmlid
citydb.property:
    <<: *surface_properties
    id_columns: [feature_id]
    allow_empty: true  # no surface attributes is valid; compute area from geometry
    scope_reference:
        relation: feature
        column: feature_id
        reference_column: id
```

Confirm matching GML IDs and dataset versions between the selected surface and
CityDB providers. `allow_empty: true` skips the row-presence check only for an
explicitly covered, existing relation with valid ID column types. Use it for
optional surface attributes, not missing/incomplete required data. The area SQL
still uses its geometry fallback when no `Flaeche` value exists.
The ways tool uses the street attributes already exported into
basedata; it no longer joins a derived database-local `feature_id` to local CityDB.
No automatic dependency scheduling or new CityDB materialization is introduced.

### FDW performance and PostGIS pushdown

Issue #171 reports these Munich buildings-basedata measurements:

| Source configuration | Runtime |
| --- | ---: |
| FDW without PostGIS pushdown | 10 min 52.5 s |
| FDW with PostGIS pushdown | 4 min 28.4 s |
| Local data | 2 min 30.4 s |

These are issue measurements, not benchmarks of this implementation. Prefer
precomputed basedata for downstream reads when its coverage and version match.
To opt in to PostGIS pushdown, set `fdw.extensions: [postgis]` after verifying
compatible PostGIS installations on both instances. Setup adds or updates the
server's `extensions` option, including on an existing server. An empty list
leaves that server option unchanged.
The option makes compatible immutable extension functions/operators eligible
for remote execution; it does not guarantee a particular query plan.
See the [PostgreSQL postgres_fdw documentation](https://www.postgresql.org/docs/17/postgres-fdw.html#POSTGRES-FDW-OPTIONS-REMOTE-EXECUTION).

On a DB test instance, prepare the views and run `EXPLAIN (VERBOSE)` on the
**owning connection**, inspecting both `Foreign Scan` and `Remote SQL` for pushed
filters/joins. Compare row counts and timings against a local reference before
accepting performance. TEMP views and joins to local boundary views can affect
pushdown; CityDB custom types must also exist compatibly on the local server.
No PostgreSQL/FDW plan or performance measurement was run by the DB-free tests.

## Developer Guide: Registering New Data Sources

### Prepare Development Environment
1.  Open `infdb-import` as a folder in your IDE.
2.  Ensure no `infdb-import` container is running (stop/remove if necessary).
3.  Open the folder in a VS Code Dev Container.
4.  Configure only the required sources as `active` and use `mode: update` for development runs.
5.  Run `clean` only on a disposable database; it resets import schemas and checkpoints.

### Registration Process

1.  **Create Script**: Create a new script in `src/` (e.g., `src/mydata.py`).
2.  **Implement Load Function**: Implement a `load(infdb: InfDB)` function.
3.  **Import**: In `main.py`, import your script:
    ```python
    from src import mydata
    ```
4.  **Register Loader**: Add the source YAML key and loader to `LOADERS` in `main.py`.
    Also register its output inventory in `src/import_state.py` and prerequisite contract in `src/dependencies.py`.
5.  **Configure**: Add configuration parameters to `configs/config-infdb-import.yml`.

## License
The infdb-import service is released under Apache License 2.0, a permissive Open Source license that allows for wide usage and distribution with minimal restrictions. See the [LICENSE](https://www.apache.org/licenses/LICENSE-2.0) file for more details.

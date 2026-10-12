---
icon: material/rocket-launch
---
# Deployment :material-rocket-launch:

The InfDB platform is designed for easy deployment using provided bash scripts that abstract complex Docker Compose commands.

!!! warning "Prerequisite"
    Ensure that **Docker** and **Docker Compose** are installed and running on your system.

## Management Commands

### Start InfDB
To start the configured InfDB services:

```bash
bash infdb.sh start
```

!!! info "Persistence"
    InfDB services will continue running in the background until manually stopped, even if the terminal is closed.

## Data Import

Add `import` to `COMPOSE_PROFILES` in `.env` (for example `db,import`) to
run **infdb-import** during `bash infdb.sh start`. Startup creates the import
YAML from `configs/config-infdb-import.yml.template` if it does not exist;
review its scope and active sources before enabling replacement.

`INFDB_IMPORT_REPLACE=false` is the safe default. Unless this variable is
explicitly set to `true` in `.env`, the importer logs why it skips the entire
import and exits successfully without connecting to the database. This also
applies to manual imports and empty databases; there is no automatic first import.
Values other than `true` skip the import (case and surrounding whitespace
are ignored).

!!! danger "Replacement import"
    With the default `clean` mode, `INFDB_IMPORT_REPLACE=true` enables the cleanup and loader
    workflow: it terminates other database connections, drops `opendata`
    and `tmp_bld` with `CASCADE`, and loads the configured sources again.
    Set it back to `false` after the intended import to prevent replacement
    on subsequent starts.

Choose `INFDB_IMPORT_MODE` in `.env`, or `infdb-import.mode` in the import YAML.
An empty environment value uses YAML; if neither is set, the mode is `clean`.
All modes require `INFDB_IMPORT_REPLACE=true`; without it, the skip-before-config
behavior above remains unchanged.

- `clean`: reset all source checkpoints, drop `opendata` and `tmp_bld`, and
  re-run the active sources using the existing cleanup workflow.
- `update`: preserve the shared schemas and changelog. Skip active sources with
  a completed checkpoint and unchanged configuration. New, changed, failed, or
  interrupted sources run again from the start of that source; their previous
  output tables are removed first to avoid appending duplicate rows.
  When combined with the transactional Census 2022 category loader, current
  category tables and their compatibility views are retained during publication.
- `remove <source>`: remove the selected source's output tables and checkpoint,
  even if the source is inactive. Use the exact YAML key, e.g. `zensus_2022` or
  `kwp-nrw`, and mark it inactive to prevent a later update from importing it again.

For a one-off mode override without editing `.env`:

```bash
bash infdb.sh import -e INFDB_IMPORT_REPLACE=true -e INFDB_IMPORT_MODE=update
bash infdb.sh import -e INFDB_IMPORT_REPLACE=true -e 'INFDB_IMPORT_MODE=remove basemap'
```

Checkpoints are stored in `infdb_import.source_checkpoint` with source name,
configuration hash, `running`/`complete`/`failed` status, completion timestamp,
and output targets. The hash includes the resolved source settings, scope,
target EPSG, and BKG settings used for scope geometry. Changing another source
or the import mode does not invalidate completed sources. The Census output
inventory also has a version in its hash, so upgrading that inventory triggers
a Census reload. Other loader code/schema changes require explicitly
invalidating affected checkpoints or planning a reimport.

Exceptions, explicit `False` results and nonzero loader exit codes produce a
nonzero importer exit status. Checkpoints do not independently verify data
completeness or detect errors that a loader only logs and then reports as success.
For example, the Bavaria DGM loader can log a missing COG and return without
registering its data. Check loader logs and expected outputs before using imported
data. After interruption, use **update** to resume; **clean** deliberately resets progress.

An existing database without checkpoints imports each active source once on
its first update. Configuration hashes do not detect changes at an unchanged
upstream URL, and downloaded files still follow each loader's cache behavior.

Before the first update of an existing database, back up the data and plan to
rebuild dependent data. After replacing Open-Meteo, BKG, LoD2 or Census outputs,
rerun the affected building-basedata processing and downstream heat-demand/LHD
calculations. In particular, rebuild `basedata.bld2ts` after Open-Meteo replacement:
new weather metadata IDs may refer to different stations or municipalities,
while existing assignments have no foreign key protecting those IDs. Retained
basedata and results are not automatically invalidated by the importer; do not
use them until their assignments and derived results have been regenerated.

Removal uses `RESTRICT`: dependencies outside the selected source cause the
transaction to fail, preserving its tables and checkpoint. Only one importer
can run at a time (database advisory lock).

OSM removal also removes tables in its dedicated staging schema. LoD2 removal
removes `building_view`, `building_surface`, and the building helper tables;
the shared `citydb` tables and raw CityGML data remain. Updating LoD2 retains
the existing CityDB import-mode behavior (`skip` by default); it does not purge
raw features outside a changed scope. Downloads and Docker volumes are retained.

To trigger a manual import run without restarting the entire stack:

```bash
bash infdb.sh import
```

On `bash infdb.sh start`, with the local `db` and `import` profiles selected,
the generated import configuration waits for PostgreSQL's TCP healthcheck
before starting the importer. The healthcheck allows ten minutes for first
initialization; set `SERVICES_POSTGRES_HEALTHCHECK_START_PERIOD` in `.env`
to adjust that grace period. A successful check ends the grace period early.
The manual `bash infdb.sh import` command always uses `--no-deps`: it assumes
the target database is already running and ready. For an
externally managed database, omit `db` from `COMPOSE_PROFILES` and configure
the database host/port in `.env`.

The import command runs a one-off container, returns its exit status, and
restores the normal Compose configuration even after failure. Other services
keep running. Optional arguments are `docker compose run` options (for
example `--build`, `--no-deps`, or `-T`), rather than `up` options.
The standalone `services/infdb-import/compose.yml` has no local database
dependency; `compose.db.yml` is merged only by the local-db configuration.

### Stop InfDB
To stop all running services **without** deleting data:

```bash
bash infdb.sh stop
```

### Remove InfDB
To stop services **and** delete all stored data (reset):

```bash
bash infdb.sh remove PROFILE_NAME
```
PROFILE_NAME can be one of the following, depending on your setup:

- `db` (database)
- `opendata` (downloaded import data)
- `*` (both database and import data)

!!! danger "Data Loss"
    This command will permanently remove all data stored in the database volumes.

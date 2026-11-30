# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- CI: the test job starts a disposable PostGIS container and runs the PostGIS SQL tests; with
  `INFDB_REQUIRE_DB_TESTS=1` pytest fails instead of skipping them when `INFDB_TEST_POSTGIS_DSN` is missing.
- CI: type-check also covers `scripts`, `tools/infdb-metadata`, `tools/buildings-to-street`, the tool template
  `tools/_framework`, `tools/pylovo-generation`, `tools/synthetic-building-import`, `tools/web-urbs`, and
  `tools/tools.py`; `services/infdb-import` (68 errors, own environment) and `tools/sunpot` remain unchecked (#72).
- `linear-heat-density`: the result column is now `linear_heat_density_residential`, since the default heat demand
  input only covers residential demand. Existing tables are migrated on initialization; `linear_heat_density` stays
  readable as a read-only generated column and in the rounded view (#138).
- **Default import config (`configs/config-infdb-import.yml.template`):** Set `dwd` to `status: not-active` by default because it requires project credentials; public demo imports work out of the box and users with credentials can re-enable `dwd`.
- **CI quality gates are now blocking:** Removed `allow_failure: true` from `pre-commit-hook`, `lint`, `type-check`,
  and `security`, replaced `safety scan` (which required an interactive account login in CI) with `pip-audit` across
  both `uv.lock` and `services/infdb-import/uv.lock`, dropped the unused `wetterdienst==0.87.0` pin in
  `services/infdb-import`, upgraded transitive packages past known advisories, and hardened `lod2._is_valid_xml`
  (explicitly disabling external entities to resolve Bandit B317).
- **Breaking (existing DB volumes):** Upgraded `infdb-db` from PostgreSQL 17 / 3DCityDB 5.1.0 to **PostgreSQL 18**
  (`timescale/timescaledb-ha:pg18` pinned by multi-arch OCI digest, `postgresql-18-pgrouting`) and **3DCityDB 5.1.4**, and aligned
  `services/infdb-import` and `tools/infdb-basedata-buildings` to `postgresql-client-18`. Added a fail-fast
  `PG_VERSION` entrypoint guard (`services/infdb-db/infdb-entrypoint.sh`), programmatic compatibility checks
  (`pyinfdb.db_compatibility`), and PostgreSQL 17 → 18 migration instructions in
  `docs/mkdocs/docs/usage/services/infdb-db.md`. Existing PostgreSQL 17 volumes cannot be booted directly: set a
  new `BASE_NAME` in `.env` to keep the PG17 volume untouched as a rollback while initializing a fresh empty PG18
  database, then restore or re-import your data before removing the old volume.
- **Upgrade order for FDW deployments:** Zensus 2022 tables were consolidated from separate `zensus_2022_{100m,1km}_*` tables into four unified `zensus_2022_*` tables (with `resolution_meters`). Upgrade and re-import the central database before upgrading FDW consumer instances so `infdb_fdw_setup` finds the unified required tables.
- **`basedata-buildings` `assign_weighted_year` NULL-weight fix & `--clean` FDW note:** Fixed `assign_weighted_year` to return `NULL` instead of `'2020-'` when census period weights are `NULL`; existing `basedata` schemas pick up the updated function when recreated (e.g., via `tools.py --clean`). Because `--clean` drops `basedata`, re-run `services/infdb-db/030_init-roles.sh` afterwards if `SERVICES_POSTGRES_FDW_SCHEMAS=basedata` is enabled.

### Added
- infdb-db: optional logins with restricted rights, switched on with `SERVICES_POSTGRES_ROLES_ENABLED` (default
  false): a read-only FDW login for `opendata` and a tool login that reads `opendata`, creates its own output schemas
  and writes to configured schemas (#166).
- `infdb.sh`: `INFDB_IMPORT_ON_START=true` (default false) makes `./infdb.sh start` run the import once after the
  services are up, like `./infdb.sh import`; a failed import fails `start` (#111).
- ro-heat: ventilation losses and internal gains after TABULA/DIN EN 12831 for the EnTiSe methods (1R0C, 1R1C),
  configurable via `air_change_rate` (shipped config 0.5 1/h, as decided in #158) and `internal_gains` (3 W/m²
  reference floor area). Based on the original change by Martin Neumayer (!128), which used a fixed 0.25 1/h.
- ro-heat: configurable heating season (`heating_season_start`/`heating_season_end`, MM-DD) sets heating outside
  the season to zero for all methods, and a configurable cooling setpoint (`cooling_setpoint`, default 24 °C) (#156).
  Based on the original change by Martin Neumayer (!125). The shipped config enables the season 10-01 to 04-30 and
  a cooling setpoint of 26 °C, so results change compared to earlier runs. With 1R0C_internal a rerun now writes 0
  for buildings without heating hours instead of keeping their previous result.
- Read-only building geometry checks for basedata-buildings (invalid or empty geometries, SRID mismatch, implausible
  shapes) in the data-quality check format (#136).
- Rounded output views (`basedata.buildings_rounded`, `ro_heat.*_rounded`, `linear_heat_density.<table>_rounded`)
  for display and export; stored values keep full precision (#137).
- Optional Zenodo synthetic building probability importer (`tools/synthetic-building-import`) with municipality scope,
  verified caching, transactional region updates, coverage reports, and public token-free downloads (`infdb.sh import --synthetic` / `--synthetic-only`).
- Optional synthetic construction-period assignment in `infdb-basedata-buildings`, using
  imported age probabilities with reproducible sampling, census fallback, and run provenance (default remains `census`).
- Nightly per-commit README Quick Start + Linear Heat Density Demo CI (`readme-demo-e2e`, `tests/ci/readme_demo_e2e.sh`) and GitLab API dispatcher (`nightly-readme-demo-dispatch`, `tests/ci/nightly_readme_dispatch.py`): automatically tests `develop`, `main`, open non-draft MRs, and recently updated draft MRs once per unique untested commit SHA (serialized with `readme-install-e2e` via `resource_group: infdb-docker-e2e`, with SQL plausibility invariants on `basedata`, `ro_heat`, and `linear_heat_density`), plus CI DAG (`needs: [setup]`), `interruptible: true`, docs-only E2E skip, and default-branch-only `pages` deploy.
- `SERVICES_BIND_IP` in `.env.template` and all service Compose files so published ports can bind to a specific interface (e.g. `127.0.0.1`) instead of all interfaces (#101).
- Blocking CI end-to-end job (`readme-install-e2e`, `tests/ci/readme_install_e2e.sh`) that builds commit-specific
  PostgreSQL 18 `infdb-db` and `infdb-import` images, verifies a fresh README install (`infdb.sh start`), runs live
  PostgreSQL 18 / 3DCityDB 5.1.4 integration tests and the PG17 upgrade guard, imports multiple data packages against an
  already-running DB (`bkg`, `tabula`, `openmeteo` TimescaleDB hypertable), verifies shared `IMPORT_DATA_VOLUME` survival
  when another installation runs `infdb.sh remove db`, and verifies cold-start `infdb.sh import` against a stopped DB.
- `SECURITY.md` with private vulnerability reporting instructions
- `CHANGELOG.md` (this file)
- JOSS paper citation in `README.md`, `CITATION.cff` (`preferred-citation`), and the documentation
- `uv.lock` is committed for the root project (CI, tests) and `services/infdb-import`, so fresh installs and CI
  resolve the same dependency versions. CI runs `uv sync --locked` and fails when the lock file is out of date.

### Fixed
- `ro-heat`: the EnTiSe methods (1R0C, 1R1C) now also write `annual_heating_demand` (kWh, peak W), so
  linear-heat-density works with them; existing schemas gain the table on the next run (#172).
- `tools/tools.sh` usage now shows the required AGS argument, propagates `docker compose up` exit codes (`--abort-on-container-failure` / `--exit-code-from`), and drops the unused fourth `OPTIONS` argument (it could never be set because the script requires exactly three arguments).
- `tools/tools.py` exits with code 130 instead of 0 when cancelled with Ctrl+C, so scripts and CI no longer treat a
  cancelled run as successful (#181).
- `linear-heat-density`: rerunning an AGS replaces its rows in a single transaction so vanished street segments do not remain, and parallel AGS workers serialize output table creation via `pg_advisory_xact_lock` (`tests/unit/test_lhd_rerun_and_init.py`).
- `ro-heat`: added unit test coverage for TABULA kJ-to-J conversion (#179, `tests/unit/test_ro_heat_tabula_units.py`).
- Leftovers of the package rename to `pyinfdb` (#121): `pgrstwatch` and `pygeowatch` require `pyinfdb`, the demo notebook imports `pyinfdb` (stored without outputs), and `gen_api_docs.py` reads `pyinfdb/` (`tests/unit/test_pyinfdb_name.py`).
- `tools/infdb-metadata`: fixed table-metadata tuple unpacking, `run()` logger handling, non-zero exit on export failure, IRI `None` fallback, password masking in connection logs, and pointed the tracked `.env` at the local InfDB stack (`tests/unit/test_infdb_metadata.py`).
- Sunpot core (`#19`): mounts the tracked `tools/sunpot/sunpotConfig.xml` read-only and propagates core run failures instead of reporting success (`tests/unit/test_sunpot_compose.py`).
- Repo hygiene & docs: removed the case-colliding duplicate `logo_InfDB_text.png` (macOS/Windows checkout collision), restored the start-page logo, stripped local Zotero file paths from `joss/paper.bib`, replaced an internal IP in setup docs with RFC 5737 documentation addresses, and aligned documented service ports / PyGeoAPI base URL with `.env.template` (`tests/unit/test_repo_hygiene.py`, `tests/unit/test_env_docs.py`).
- `pre-commit`: replaced the custom Python UTF-8 encoding hook with `ruff`'s `E902` check (#75, `tests/unit/test_utf8_hook.py`).
- Sunpot credentials: stopped tracking `tools/sunpot/.env` and `tools/sunpot/config-sunpot.yml` (replaced by
  `tools/sunpot/config-sunpot.yml.template`, `.gitignore` rules, compose defaults, and a unit test preventing tracked
  GitLab tokens or local credential files).
- Shared import volume & `infdb.sh import` flow: declared `infdb-import-data` as an `external: true` volume named via
  `IMPORT_DATA_VOLUME` (default `infdb-import-data`), created idempotently on demand by `infdb.sh start` and
  `infdb.sh import`, so fresh installations work without a pre-existing volume while `infdb.sh remove` on one
  installation cannot delete the shared download cache of others. Versioned default service image tags to
  `infdb/db:pg18` and `infdb/infdb-import:pg18` (overridable via `INFDB_DB_IMAGE`/`INFDB_IMPORT_IMAGE`) so upgrades
  automatically build PG18 images instead of reusing cached PG17 `:latest` images. Updated `infdb.sh import` to
  start/wait for background services (`--pull never --no-recreate --wait`) with a quoted TCP healthcheck
  (`pg_isready -h 127.0.0.1`), run only `infdb-import` in the foreground with `--exit-code-from infdb-import`,
  redact DB passwords in `InfdbClient` and `services/infdb-import/main.py` logs, and propagate failures in `main.py`,
  `bkg.py`, `openmeteo.py`, and `create_building_tables`.
- Fresh installs: pin SQLAlchemy `<2.1` and use the explicit `postgresql+psycopg2` driver.
  SQLAlchemy 2.1 defaults to psycopg (v3) and breaks `pandas.to_sql` in the bkg, osm, tabula and openmeteo loaders.
- PLZ import: the ArcGIS layer 0 download (`plz-5stellig`) was retired; the loader now uses layer 4
  (`PLZ_Gemeinde_Kreis`) and renames `postal_code` to `plz`. Layer 4 has no `einwohner`, `qkm` or `note`;
  these columns stay in `opendata.postcodes_germany` but are empty. Existing installations keep their own
  `configs/config-infdb-import.yml`: copy `url`, `filename` and `layer` of the `plz` source from the template.
- PLZ download: keeps the file only if it looks like a complete GeoJSON FeatureCollection (start and end are checked). ArcGIS Hub answers with a
  "Pending" status while it regenerates the export; that response was cached as the data file.
- Synthetic building import: ignore macOS metadata entries when extracting the prediction GeoPackage from a ZIP.
- OSM import on ARM hosts (e.g. Apple Silicon): the amd64-only pgosm-flex image now runs under amd64 emulation
  instead of failing with "no matching manifest"; the Docker CLI in the import image matches the build architecture.
- Import no longer drops the `opendata` schema before loading; each loader replaces only its own tables, so a failed
  download or loader no longer wipes the tables of the other sources. Some loaders still empty their own table before
  the new data is complete (openmeteo, the census COPY). `import_layers` now overwrites every distinct target table once instead
  of appending all layers after the first. Tables of sources that were switched off are no longer removed automatically.
- Exit codes: `tools/tools.sh` and `tools/tools.py` now exit non-zero when a tool container or AGS fails.
- Import with `bkg` inactive (#174): the `opendata` schema was only created by the bkg loader, so e.g. a LoD2-only run
  failed. The import now creates the schemas of all active sources before the loaders start. Resolving the scope
  without `opendata.bkg_vg5000_gem` stops with a message that names the table and the `bkg` source.
- `./infdb.sh import` right after a fresh start (#163): the importer checked the database once and failed while
  PostgreSQL was still initialising. It now retries for about two minutes (`INFDB_DB_WAIT_ATTEMPTS`, default 60,
  2 s apart). The infdb-db healthcheck uses TCP (`pg_isready -h 127.0.0.1`), because the temporary initdb server
  answers only on the Unix socket, and has a 60 s start period.
- The import reports failures of the BKG boundaries and the derived building tables (`building_view`,
  `building_surface`) in its summary and exits with code 1; the other loaders still run after a BKG failure.
  Open-Meteo fails when its metadata table cannot be recreated, and otherwise loads all remaining variables before
  failing with the failed variables and grid ids. OSM fails, instead
  of reporting success, when its staging schema stays empty after the pgosm-flex import or any error occurs
  (#155, #173). `tests/unit/test_import_failure_reporting.py` covers each case.
- `fdw.status: active` in `config-infdb-import.yml` now sets up the Foreign Data Wrapper: the import read the
  wrong config path (`sources.fdw.status`) and never ran the FDW setup. The template default is now `not-active`
  (was `not-inactive`).
- Tool containers (ro-heat, linear-heat-density, infdb-basedata-buildings, infdb-basedata-ways, buildings-to-street,
  web-urbs and the tool template) keep their uv virtual environment in `/opt/venv` instead of the bind-mounted tool
  directory, so parallel AGS runs no longer share and rebuild one `.venv` (#180). Downloaded packages stay in
  `tools/.uv-cache` (git-ignored, kept by `down --volumes`), so a new run does not download them again. The dev
  containers use `/opt/venv/bin/python` as interpreter.

### Security
- Logs no longer contain the database password or the WebDAV token: the import service masks them in the
  "Database parameters" line, in executed commands (`citydb -p`, psql URIs, ogr2ogr `PG:` strings) and in their
  output; pyinfdb masks them in `InfdbClient` messages and `str(client)`. New helpers `pyinfdb.mask_db_params` and
  `pyinfdb.redact`.
- Database passwords with special characters (`@ : / #`) work: the psql URI is percent-encoded and pyinfdb builds
  its SQLAlchemy URL with `URL.create` (driver stays `postgresql+psycopg2`).

## [4.1.4] - 2026-06-09

- Release archived on Zenodo: https://doi.org/10.5281/zenodo.20609117
- Described in the JOSS paper: Buchenberg et al., (2026). InfDB: An Open Source Energy and Infrastructure Data Ecosystem for Modeling and Planning. *Journal of Open Source Software*, 11(122), 10458. https://doi.org/10.21105/joss.10458

For changes prior to this file's introduction, see the [commit history](https://github.com/tum-ens/InfDB/commits/).

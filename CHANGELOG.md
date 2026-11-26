# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed
- **Breaking (existing DB volumes):** Upgraded `infdb-db` from PostgreSQL 17 / 3DCityDB 5.1.0 to **PostgreSQL 18**
  (`timescale/timescaledb-ha:pg18` pinned by multi-arch OCI digest, `postgresql-18-pgrouting`) and **3DCityDB 5.1.4**, and aligned
  `services/infdb-import` and `tools/infdb-basedata-buildings` to `postgresql-client-18`. Added a fail-fast
  `PG_VERSION` entrypoint guard (`services/infdb-db/infdb-entrypoint.sh`), programmatic compatibility checks
  (`pyinfdb.db_compatibility`), and PostgreSQL 17 → 18 migration instructions in
  `docs/mkdocs/docs/usage/services/infdb-db.md`. Existing PostgreSQL 17 volumes cannot be booted directly: set a
  new `BASE_NAME` in `.env` to keep the PG17 volume untouched as a rollback while initializing a fresh empty PG18
  database, then restore or re-import your data before removing the old volume.

### Added
- Blocking Proxmox CI end-to-end job (`readme-install-e2e`, `tests/ci/readme_install_e2e.sh`) that builds commit-specific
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
- Shared import volume & `infdb.sh import` flow: declared `infdb-import-data` as an `external: true` volume named via
  `IMPORT_DATA_VOLUME` (default `infdb-import-data`), created idempotently on demand by `infdb.sh start` and
  `infdb.sh import`, so fresh installations work without a pre-existing volume while `infdb.sh remove` on one
  installation cannot delete the shared download cache of others. Updated `infdb.sh import` to start/wait for
  background services (`--wait`) using a TCP PostgreSQL healthcheck (`pg_isready -h 127.0.0.1`), run only
  `infdb-import` in the foreground with `--exit-code-from infdb-import` (leaving an already-running DB untouched), and
  exit non-zero in `services/infdb-import/main.py` when any loader fails.
- Fresh installs: pin SQLAlchemy `<2.1` and use the explicit `postgresql+psycopg2` driver.
  SQLAlchemy 2.1 defaults to psycopg (v3) and breaks `pandas.to_sql` in the bkg, osm, tabula and openmeteo loaders.

### Fixed
- PLZ import: the ArcGIS layer 0 download (`plz-5stellig`) was retired; the loader now uses layer 4
  (`PLZ_Gemeinde_Kreis`) and renames `postal_code` to `plz`. Layer 4 has no `einwohner`, `qkm` or `note`;
  these columns stay in `opendata.postcodes_germany` but are empty. Existing installations keep their own
  `configs/config-infdb-import.yml`: copy `url`, `filename` and `layer` of the `plz` source from the template.
- PLZ download: keeps the file only if it looks like a complete GeoJSON FeatureCollection (start and end are checked). ArcGIS Hub answers with a
  "Pending" status while it regenerates the export; that response was cached as the data file.

## [4.1.4] - 2026-06-09

- Release archived on Zenodo: https://doi.org/10.5281/zenodo.20609117
- Described in the JOSS paper: Buchenberg et al., (2026). InfDB: An Open Source Energy and Infrastructure Data Ecosystem for Modeling and Planning. *Journal of Open Source Software*, 11(122), 10458. https://doi.org/10.21105/joss.10458

For changes prior to this file's introduction, see the [commit history](https://github.com/tum-ens/InfDB/commits/).

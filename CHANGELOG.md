# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- `SECURITY.md` with private vulnerability reporting instructions
- `CHANGELOG.md` (this file)
- JOSS paper citation in `README.md`, `CITATION.cff` (`preferred-citation`), and the documentation
- `uv.lock` is committed for the root project (CI, tests) and `services/infdb-import`, so fresh installs and CI
  resolve the same dependency versions. CI runs `uv sync --locked` and fails when the lock file is out of date.
- `IMPORT_DATA_VOLUME` in `.env` sets the name of the import data volume (default `infdb-import-data`, shared by
  all installations on a host); the import, db and http services all use it
- `SERVICES_BIND_IP` in `.env` sets the host address for all published service ports (PostgreSQL, pgAdmin,
  Jupyter, FastAPI, PyGeoAPI, PostgREST, infdb-http, Sunpot CityDB); unset keeps binding to all interfaces, IPv4
  and IPv6 (#101).
- Rounded output views (`basedata.buildings_rounded`, `ro_heat.*_rounded`, `linear_heat_density.<table>_rounded`)
  for display and export; stored values keep full precision (#137).
- Read-only building geometry checks for basedata-buildings (invalid or empty geometries, SRID mismatch, implausible
  shapes) in the data-quality check format (#136).
- ro-heat: regression test for the TABULA specific heat conversion from kJ/(kg K) to J/(kg K) (#179).
- ro-heat: configurable heating season (`heating_season_start`/`heating_season_end`, MM-DD) sets heating outside
  the season to zero for all methods, and a configurable cooling setpoint (`cooling_setpoint`, default 24 °C) (#156).
  Based on the original change by Martin Neumayer (!125). The shipped config enables the season 10-01 to 04-30 and
  a cooling setpoint of 26 °C, so results change compared to earlier runs. With 1R0C_internal a rerun now writes 0
  for buildings without heating hours instead of keeping their previous result.
- ro-heat: ventilation losses and internal gains after TABULA/DIN EN 12831 for the EnTiSe methods (1R0C, 1R1C),
  configurable via `air_change_rate` (shipped config 0.5 1/h, as decided in #158) and `internal_gains` (3 W/m²
  reference floor area). Based on the original change by Martin Neumayer (!128), which used a fixed 0.25 1/h.


### Fixed
- The import data volume is `external` again (reverts the quick fix in `662aab3`): `infdb.sh` creates it when it is
  missing, and `./infdb.sh remove` (`docker compose down -v`) of one installation no longer deletes the import data
  that other installations on the same host share.
- Fresh installs: pin SQLAlchemy `<2.1` and use the explicit `postgresql+psycopg2` driver.
  SQLAlchemy 2.1 defaults to psycopg (v3) and breaks `pandas.to_sql` in the bkg, osm, tabula and openmeteo loaders.

### Fixed
- PLZ import: the ArcGIS layer 0 download (`plz-5stellig`) was retired; the loader now uses layer 4
  (`PLZ_Gemeinde_Kreis`) and renames `postal_code` to `plz`. Layer 4 has no `einwohner`, `qkm` or `note`;
  these columns stay in `opendata.postcodes_germany` but are empty. Existing installations keep their own
  `configs/config-infdb-import.yml`: copy `url`, `filename` and `layer` of the `plz` source from the template.
- PLZ download: keeps the file only if it looks like a complete GeoJSON FeatureCollection (start and end are checked). ArcGIS Hub answers with a
  "Pending" status while it regenerates the export; that response was cached as the data file.

### Fixed
- OSM import on ARM hosts (e.g. Apple Silicon): the amd64-only pgosm-flex image now runs under amd64 emulation
  instead of failing with "no matching manifest"; the Docker CLI in the import image matches the build architecture.
- LoD2: corrupted or truncated CityGML tiles (from segmented aria2c downloads or the local cache) are detected by an
  XML check and downloaded again individually, instead of breaking the citydb import. This covers the direct `.gml`
  downloads (NRW, Bavaria); GML files extracted from ZIP archives (Baden-Württemberg, Hesse) are not checked yet.
- Import no longer drops the `opendata` schema before loading; each loader replaces only its own tables, so a failed
  download or loader no longer wipes the tables of the other sources. Some loaders still empty their own table before
  the new data is complete (openmeteo, the census COPY). `import_layers` now overwrites every distinct target table once instead
  of appending all layers after the first. Tables of sources that were switched off are no longer removed automatically.
- Config template: the `dwd` source is off by default. It needs `WEBDAV_NEED_INTERNAL_ACCESS_TOKEN` (NEED cloud access),
  and without it every default import failed.
- `infdb.sh import` and `tools/tools.py` exit non-zero when an import loader or a tool container fails, so CI and
  scripts can detect failures. `infdb.sh import` no longer accepts `-d`, and extra `up` options (e.g.
  `--no-recreate`) apply only to the importer, not to the services it starts in the background.

### Fixed
- Leftovers of the package rename to `pyinfdb` (#121): the `pgrstwatch` and `pygeowatch` workspaces required a
  package `infdb`, so `uv lock`/`uv sync` in their containers failed; the demo notebook imported `from infdb`;
  `gen_api_docs.py` looked for a non-existent `infdb/` directory. The demo notebook is stored without outputs.
  `tests/unit/test_pyinfdb_name.py` guards all three.
- `tools/infdb-metadata` runs again: both metadata exports crashed with a `ValueError` (4-tuples unpacked into 3
  names) as soon as a schema had tables; `python src/infdb_metadata.py` called `run()` without its logger; `main.py`
  ignored a failed export and exited with 0; IRIs contained `None` when `DB_NAME` was unset (now the connected
  database name); the connection log showed the password. `tests/unit/test_infdb_metadata.py` covers all five.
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
- Tool containers (ro-heat, linear-heat-density, infdb-basedata-buildings, infdb-basedata-ways, buildings-to-street
  and the tool template) keep their uv virtual environment in `/opt/venv` instead of the bind-mounted tool
  directory, so parallel AGS runs no longer share and rebuild one `.venv` (#180). Downloaded packages stay in
  `tools/.uv-cache` (git-ignored, kept by `down --volumes`), so a new run does not download them again. The dev
  containers use `/opt/venv/bin/python` as interpreter.
- Sunpot core mounts the tracked `tools/sunpot/sunpotConfig.xml` read-only instead of a removed path, which Docker
  had replaced with an empty directory ("Premature end of file"), and a failing core run now stops the Compose run
  instead of reporting success (#19).
- `tools/tools.py` exits with code 130 instead of 0 when cancelled with Ctrl+C, so scripts and CI no longer treat a
  cancelled run as successful (#181).
- `tools/tools.sh` usage now shows the required AGS argument; the unused fourth `OPTIONS` argument was removed (it
  could never be set because the script requires exactly three arguments).
- linear-heat-density: rerunning an AGS no longer keeps street segments that vanished after re-segmentation (the
  rows of the AGS are deleted before the insert, in the same transaction), and parallel workers now wait for the
  output table (`pg_advisory_xact_lock`) instead of failing after a fixed 3 s sleep.
- ro-heat: the EnTiSe methods (1R0C, 1R1C) now also write `annual_heating_demand` (kWh, peak W), so
  linear-heat-density works with them; existing schemas gain the table on the next run (#172).
- Removed the duplicate `logo_InfDB_text.png`, which collided with `logo_infdb_text.png` on case-insensitive file
  systems (macOS, Windows), local Zotero `file` fields with home directory paths from `joss/paper.bib`, and an
  internal IP address from the environment variable docs. `tests/unit/test_repo_hygiene.py` rejects tracked paths
  that differ only in case, home directory paths and private IPv4 addresses in tracked text files.
- The InfDB logo on the documentation start page is visible again (`width="00"` → `200`).

### Security
- `services/infdb-import` requires python-dotenv `>=1.2.2,<2` (was `1.0.1`) because of CVE-2026-28684
  (`set_key`/`unset_key` could overwrite a symlink target).
- Postal-code downloads accept only HTTP(S) URLs and use a timeout; five `psql` and raster calls pass argument lists
  instead of using `shell=True`.
- The LoD2 XML check parses with external entities explicitly disabled (bandit B317); a test covers it.
- Dependency audit: `pip-audit` replaces `safety` in the `security` CI job (safety needs an account and failed in
  every pipeline). It checks `uv.lock` and `services/infdb-import/uv.lock`. Updated because of known
  vulnerabilities: certifi, filelock, pillow, virtualenv (root) and certifi, pillow (`services/infdb-import`).
- `services/infdb-import` no longer depends on `wetterdienst==0.87.0`. Its loader is disabled in `main.py`, and the
  pin held aiohttp, fsspec, lxml, pyarrow, pypdf and scikit-learn at versions with known vulnerabilities.

- Sunpot: `tools/sunpot/.env` and `tools/sunpot/config-sunpot.yml` are no longer tracked; the `.env` contained an LRZ
  GitLab access token (revoked). Copy `config-sunpot.yml.template` to `config-sunpot.yml` and enter your own
  credentials; `generate-env.py` writes `.env` from it. A unit test fails if a GitLab token or one of these files is
  tracked again. After pulling, a locally modified `config-sunpot.yml` stays in place; an unmodified one is removed.
  `generate-env.py` no longer imports the removed `src.core` module; `GML_DIR` and `SUNSET_DIR` come from the config.
- Logs no longer contain the database password or the WebDAV token: the import service masks them in the
  "Database parameters" line, in executed commands (`citydb -p`, psql URIs, ogr2ogr `PG:` strings) and in their
  output; pyinfdb masks them in `InfdbClient` messages and `str(client)`. New helpers `pyinfdb.mask_db_params` and
  `pyinfdb.redact`.
- Database passwords with special characters (`@ : / #`) work: the psql URI is percent-encoded and pyinfdb builds
  its SQLAlchemy URL with `URL.create` (driver stays `postgresql+psycopg2`).

### Changed
- CI: `pre-commit-hook`, `type-check` and `security` block the pipeline (they ran with `allow_failure` before).

## [4.1.4] - 2026-06-09

- Release archived on Zenodo: https://doi.org/10.5281/zenodo.20609117
- Described in the JOSS paper: Buchenberg et al., (2026). InfDB: An Open Source Energy and Infrastructure Data Ecosystem for Modeling and Planning. *Journal of Open Source Software*, 11(122), 10458. https://doi.org/10.21105/joss.10458

For changes prior to this file's introduction, see the [commit history](https://github.com/tum-ens/InfDB/commits/).

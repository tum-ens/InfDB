---
icon: material/map-marker
---

# Fresh Neuburg setup with public Zenodo predictions

This walkthrough starts with an empty checkout and a separate database for
**Neuburg an der Donau, AGS `09185149`**. It imports the usual source data,
downloads the publicly published prediction dataset without a token, and then runs
the existing building base-data tool with synthetic construction-period probabilities.

## 1. Requirements and checkout

Install/start Docker Engine with Compose, Git, and Bash 4 or newer. On macOS,
`infdb.sh` requires a recent Bash rather than the bundled Bash 3.2. No host Python
or Zenodo account is required for the Docker commands below.

After this change is merged, clone the project normally:

```bash
git clone --recurse-submodules https://git-ce.rwth-aachen.de/need/NEED-infdb.git infdb-neuburg-fresh
cd infdb-neuburg-fresh
```

While the feature branch is still local and unpushed, test a fresh clone of that
local branch instead. Substitute the absolute path to your existing checkout:

```bash
git clone --branch feature/zenodo-synthetic-building-import \
  /absolute/path/to/NEED-infdb infdb-neuburg-fresh
cd infdb-neuburg-fresh
```

A Git clone copies committed code but does not copy the original checkout's ignored
`.env`, downloaded files, or reports. The commands below do not delete the original
database. Avoid running two imports against the same database at once.

## 2. Configure `.env`

```bash
cp .env.template .env
cp configs/config-infdb-import.yml.template configs/config-infdb-import.yml
```

Edit the existing entries in `.env` to these values. The distinct base name and
port avoid collisions with a local instance already using `54328`:

```dotenv
COMPOSE_PROFILES=db
BASE_NAME=infdb-neuburg-fresh
SERVICES_POSTGRES_DB=infdb
SERVICES_POSTGRES_USER=infdb_user
SERVICES_POSTGRES_PASSWORD=infdb
SERVICES_POSTGRES_HOST=host.docker.internal
SERVICES_POSTGRES_EXPOSED_PORT=54329
SERVICES_POSTGRES_EPSG=25832

SYNTHETIC_ZENODO_BASE_URL=https://zenodo.org
SYNTHETIC_ZENODO_RECORD_ID=<PUBLISHED_VERSION_RECORD_ID>
SYNTHETIC_ZENODO_FILENAME=need_lod2_building_probabilities.gpkg.zip
SYNTHETIC_GPKG_LAYER=building_probabilities
SYNTHETIC_REFRESH=false
SYNTHETIC_DB_SCHEMA=synthetic_building_energy
BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic
```

Replace `<PUBLISHED_VERSION_RECORD_ID>` with the number in the dataset's public
`https://zenodo.org/records/<number>` URL. Use the actual published version ID,
not an unpublished draft link or a reserved DOI. The filename must match the public
record exactly. No `SYNTHETIC_ZENODO_TOKEN` or mode setting is used.

The record API supplies the file link and checksum. If you later publish a new
version, update the configured record ID deliberately so imports remain reproducible.

## 3. Limit source scope to Neuburg

In `configs/config-infdb-import.yml`, keep all the template's other configuration
sections, but replace the top-level instance name and **entire scope list** with:

```yaml
infdb-import:
    name: "neuburg"
    scope:
        - "09185149"
    # Keep the remaining configuration from the template below these keys.
```

Do not replace the whole configuration file with this short excerpt. Remove the
active Oberhausen entry and any other active municipality/prefix from `scope`.

Set the immediate `status` under each relevant `infdb-import.sources` entry:

| Source | Status | Purpose |
| --- | --- | --- |
| `bkg` | `active` | Boundaries, AGS selection, and grids |
| `lod2` | `active` | Building IDs and geometry; enable Bavaria |
| `zensus_2022` | `active` | Census building/population inputs and age fallback |
| `basemap` | `active` | Land use and mixed-use classification |
| `osm` | `active` | Building/context inputs for mixed-use classification |
| `plz` | `active` | Postal-code assignment |
| `openmeteo` | `active` | Building/time-series links |
| `tabula` | `active` | Retain if you plan to run RO-heat afterward |
| `package`, `need`, `opendata_bavaria` | `not-active` | Not needed for this walkthrough |
| `kwp-nrw`, `kwp-nrw-oberhausen` | `not-active` | Other-region datasets |
| `gebaeude-neuburg`, `dwd`, `waermeatlas-hessen-bensheim`, `nrw-opencloud` | `not-active` | Optional/internal cloud datasets; no credentials needed here |

Keep the enabled census datasets from the template; the base-data tool also uses
2011 building-type information provided by the census loader. Disable FDW setup
(`infdb-import.fdw.status: not-active`) for this independent local instance.

Under `sources.lod2`, enable `bavaria` and disable the other region entries. Under
OSM, keep `region: europe/germany` and `subregion: bayern`.

The **processing scope is Neuburg**. Some upstream files cover Bavaria or Germany,
so downloads can still be large. In particular, the OSM template requests 8 GB RAM;
check Docker's memory/disk allocation before starting the full import. Preserve
all required source inputs even though age probabilities come from Zenodo.

## 4. Start the empty database

```bash
bash infdb.sh start
docker compose ps
```

Wait until PostgreSQL reports `healthy`. The new instance's database volume is
`infdb-neuburg-fresh-db-data`; it is separate from the earlier local test database.
The source-download volume `infdb-import-data` is shared across instances and may
reuse cached upstream downloads. The Zenodo cache is in this checkout's `data/`.

## 5. Import source data and predictions

```bash
bash infdb.sh import --synthetic
```

Wait for successful completion. This first imports the configured source data and
builds `opendata.building_view`, then anonymously downloads the Zenodo ZIP, verifies
its checksum, extracts the GeoPackage, matches Neuburg IDs, and commits predictions.
A failed source loader prevents the synthetic step.

To retry only the Zenodo/prediction step after the source import succeeds:

```bash
bash infdb.sh import --synthetic-only
```

Do not use `--synthetic-only` on an empty database: it requires the BKG/LoD2 tables.

## 6. Run basedata-buildings

Build its existing image explicitly for a new checkout, then run the single AGS:

```bash
docker compose --env-file .env -f tools/compose.yml build infdb-basedata-buildings
bash tools/tools.sh -t infdb-basedata-buildings 09185149
```

Stage 09 uses matched building-level age probabilities with the configured seed,
then census grid/nearest/state fallback for unmatched buildings. Logs show the
synthetic/census/unresolved counts. Other base-data processing runs as usual; it
still needs all of its standard input tables.

Additional tools, such as RO-heat, retain their own configuration and prerequisites.
This walkthrough validates the source-to-construction-period flow; it does not
configure every optional InfDB analysis tool.

## 7. Inspect the result

From this fresh checkout:

```bash
docker compose exec postgres psql -U infdb_user -d infdb
```

Then run:

```sql
SELECT ags, count(*)
FROM synthetic_building_energy.building_probabilities
GROUP BY ags;

SELECT construction_year, count(*)
FROM basedata.buildings
WHERE gemeindeschluessel = '09185149'
GROUP BY construction_year
ORDER BY construction_year;

SELECT p.lod2_id, b.construction_year, d.record_id
FROM synthetic_building_energy.building_probabilities p
JOIN basedata.buildings b ON b.objectid = p.lod2_id AND b.gemeindeschluessel = p.ags
JOIN synthetic_building_energy.dataset_versions d ON d.id = p.dataset_version_id
WHERE p.ags = '09185149'
LIMIT 10;
```

Coverage reports and cached downloads are under
`data/synthetic-building-import/`. Exact counts depend on the published dataset,
LoD2 version, and base-data filters; do not treat earlier local counts as fixed.

## Troubleshooting

- **Zenodo 401/403/404:** check that both the record and its file are published and
  public and that the version ID/filename are correct. A token is not used.
- **Source download timeout:** retry the source import after checking upstream
  availability. An empty or partial source import is not a successful test.
- **Missing census/OSM/basemap/time-series table:** restore the required source
  statuses above and finish their import before running basedata-buildings.
- **Existing incompatible probability table:** choose a new
  `SYNTHETIC_DB_SCHEMA` for both steps or use the new database volume in this guide.
- **Dependency errors in an old checkout/image:** rebuild the images and refresh
  any old development-container virtual environments. The shared Python package
  pins SQLAlchemy to the compatible 2.0 series for its psycopg2 client and bundled
  GeoAlchemy2; do not reuse a manually upgraded SQLAlchemy 2.1 environment.

See the [integration reference](synthetic-building-import.md) for schema, rerun,
validation, caching, and construction-period sampling details.

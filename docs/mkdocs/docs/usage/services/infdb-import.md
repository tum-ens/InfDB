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

The Foreign Data Wrapper (FDW) to a central InfDB instance is configured in its own block `infdb-import.fdw`, beside `sources`. Set `fdw.status: active` to set it up before the import; see the template `configs/config-infdb-import.yml.template` for the connection settings.

## Data Storage
The downloaded and processed raw data files are stored in a dedicated volume within the Docker environment (`infdb-import-data`). This ensures persistence between runs while allowing easy removal without enhanced privileges.

The volume is declared `external`: `./infdb.sh start` and `./infdb.sh import` create it if it does not exist, and `./infdb.sh remove` never deletes it, so removing one installation keeps the download cache of all others. To delete the import data, stop every installation that uses the volume and run `docker volume rm infdb-import-data` (or the name set in `IMPORT_DATA_VOLUME`). Stacks started without `infdb.sh` (the `infdb-http` service, dev containers) need the volume to exist; the import dev container creates it in its `initializeCommand`.

!!! warning "Parallel imports"
    Several installations can read the shared volume at the same time. Running `./infdb.sh import` in two installations at the same time is not safe yet: downloads, unpacked files and LoD2 tiles use fixed paths in the volume, so concurrent imports can overwrite or remove each other's files. Run imports that share a volume one after another, or give an installation its own volume via `IMPORT_DATA_VOLUME`. Installations that import different regions should use separate volumes even then: some processed files have fixed names (for example the DGM1 mosaic `dgm1_scope_cogs.vrt`) and always describe the region imported last.

By default, all installations on the same host share this volume and therefore its download cache. To give an installation its own cache, set `IMPORT_DATA_VOLUME` in `.env` to a unique name (for example `infdb-demo-import-data`).

!!! note "OpenStreetMap on ARM hosts (e.g. Apple Silicon)"
    The OSM source starts the [pgosm-flex](https://github.com/rustprooflabs/pgosm-flex) container via the host Docker daemon. pgosm-flex only publishes `linux/amd64` images, so on ARM hosts it runs under amd64 emulation, which is noticeably slower. Docker Desktop provides this emulation by default (enable "Use Rosetta for x86_64/amd64 emulation" for better speed); on native Linux ARM hosts, register it once with `docker run --privileged --rm tonistiigi/binfmt --install amd64`.

## Import Status
At the end of a run, the import logs which steps succeeded and which failed: the BKG boundaries, every loader process and the derived building tables (`building_view`, `building_surface`). If any of them failed, the container exits with code 1, so `./infdb.sh import` and CI report the failed import. A failed step does not stop the others: the loaders still run when BKG fails (they use the boundaries already in the database), and Open-Meteo loads all remaining variables before it reports the failed ones with their grid id. OSM fails when the pgosm-flex import leaves the staging schema unpopulated.

## Developer Guide: Registering New Data Sources

### Prepare Development Environment
1.  Open `infdb-import` as a folder in your IDE.
2.  Ensure no `infdb-import` container is running (stop/remove if necessary).
3.  Open the folder in a VS Code Dev Container.
4.  In `main.py`, comment out the following lines to speed up development cycles (schema dropping and unnecessary sources):
    ```python
    # Drop schema "opendata" for clean development runs
    # with infdb.connect() as db:
    #       db.execute_query("DROP SCHEMA IF EXISTS opendata CASCADE;")
    ```
5.  Comment out specific data loading processes in `main.py` that you don't need for your current task.

### Registration Process

1.  **Create Script**: Create a new script in `src/` (e.g., `src/mydata.py`).
2.  **Implement Load Function**: Implement a `load(infdb: InfDB)` function. Log errors with the source and file or AGS, then let them propagate (or call `sys.exit(1)`), so the loader is reported as failed.
3.  **Import**: In `main.py`, import your script:
    ```python
    from src import mydata
    ```
4.  **Add Process**: Add a new process to the `processes` list in `main.py`:
    ```python
    processes.append(mp.Process(target=mydata.load, args=(infdb,), name="mydata"))
    ```
5.  **Configure**: Add configuration parameters to `configs/config-infdb-import.yml`.

## License
The infdb-import service is released under Apache License 2.0, a permissive Open Source license that allows for wide usage and distribution with minimal restrictions. See the [LICENSE](https://www.apache.org/licenses/LICENSE-2.0) file for more details.

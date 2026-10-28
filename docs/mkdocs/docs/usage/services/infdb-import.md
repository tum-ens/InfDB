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
- Input data of pyGRETA (see below)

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

### pyGRETA input data
The source `pygreta` loads the input data of [pyGRETA](https://github.com/tum-ens/pyGRETA) from a local copy of its database folder `0_database`. Set `PYGRETA_DATA_DIR` in `.env` to that folder; it is mounted read-only into the container.

- The global datasets are cut to a box around the land area and the exclusive economic zone of `extent.countries`, rounded to MERRA-2 cells plus `extent.buffer_cells`.
- Everything stays in EPSG:4326 on the grid of the source files, so that pyGRETA reads the same values as from the files.
- Rasters become in-db raster tables, vectors are loaded with ogr2ogr (spatial filter, no clipping, original column names), CSV files with pandas.
- MERRA-2 is stored as time series in `merra2_ts_metadata` (one row per cell and variable) and the hypertable `merra2_ts_data`; `merra2.years` selects the years.
- The data is written to the schema `opendata_global`, which is not dropped at the start of a run. Only the active datasets are replaced; `opendata_global.pygreta_import` lists the source and the extent of each table, and for rasters the position of the cut in the source file (pyGRETA addresses pixels by their index in the source file).
- Run pyGRETA with `PYGRETA_STORE=postgis` and the `SERVICES_POSTGRES_*` variables of `.env` to read its inputs from the database.

## Data Storage
The downloaded and processed raw data files are stored in a dedicated volume within the Docker environment (`infdb-import-data`). This ensures persistence between runs while allowing easy removal without enhanced privileges.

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
2.  **Implement Load Function**: Implement a `load(infdb: InfDB)` function.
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
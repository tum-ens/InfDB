# Data Pipeline

The data pipeline of the `InfDB-basedata-buildings` is shown in the following figure. It consists of three main stages: data transformation, validation and enrichment. The pipeline is designed to process building-related data from various sources and prepare it for use in InfDB.
![Data Pipeline infdb-basedata-buildings](data-pipeline.png)

**Data Transformation**: LOD2 data is processed and combined with Zensus 2022 data to derive key building characteristics — such as building type and construction period — that are required for downstream tools (e.g. RO-heat).

**Data Validation**: Once building characteristics are assigned, aggregated values at the grid-cell level are calculated. These are then refined and validated using Zensus 2022 data available at 100 m × 100 m and 1 km × 1 km grid resolutions.

**Data Enrichment**: Where LOD2 attributes (e.g. building height or number of above-ground storeys) are missing, these values are estimated using average characteristics from neighbouring buildings.
### Output Data

The main output of the tool is:

- Detailed Building Information (e.g. Building Type, Number of Households, Number of floors)
- Building Time Series Information - specified using geographical location (e.g. openmeteo hourly temperature)

The output datasets are stored in the `basedata` schema of the InfDB PostgreSQL database. It contains the following tables:

- buildings_grid_100m: Contains Zensus 2022 building information for 100m x 100m grid cells (number of inhabitants, average household size, distribution of building types, distribution of construction years).
- buildings_grid_1km: Contains Zensus 2022 building information for 1km x 1km grid cells (number of inhabitants, average household size, distribution of building types, distribution of construction years).
- buildings: Contains information for each specific building defined in the LOD2 database within the chosen AGS (height, floor area, number of floors, building use, building type, number of occupants, number of households, construction period, geographical information)
- buildings_rounded: View on `buildings` for display and export; height and floor areas rounded to one decimal (0.1 m, 0.1 m²). The table keeps full precision for downstream tools.
- bld2ts: Relates every building in the LOD2 database with its specific time series data within the chosen AGS (openmeteo hourly temperature)

### Optional building-level construction periods

With `BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic`, stage 09 first uses the
building-specific age probabilities imported from Zenodo. The existing weighted
sampler and seed determine the construction period. Census grid/nearest/state
fallbacks fill only unmatched buildings. With the default `census` setting the
original source selection is retained. See [configuration and usage](usage.md#construction-period-source).

### Geometry Checks

Read-only checks under `checks/sql` list buildings whose geometry needs a closer look (#136): missing, empty or invalid footprints and centroids (`building_geometry_invalid`), an SRID other than the configured EPSG (`building_geometry_srid`) and implausible shapes such as slivers or parts scattered far apart (`building_geometry_implausible_shape`, a heuristic). Each file starts with a `-- key: value` header (name, severity `warn`, threshold) and returns one row per flagged building of an AGS. The checks never change data. With `SILENT_CHECKS=on` (set by the weekly CI run, default `off`) the tool runs them after its SQL pipeline, together with the other checks listed under [Data Quality Checks](data-quality-checks.md). To run one by hand:

```bash
sed -e 's/{output_schema}/basedata/g' -e 's/{ags}/09185149/g' -e 's/{EPSG}/25832/g' \
    tools/infdb-basedata-buildings/checks/sql/building_geometry_invalid.sql | psql "$DATABASE_URL"
```

# Usage

## Requirements Input Data
- LOD2 building data
- Census 2022
- Openmeteo data

## Configuration
The tool can be configured via the configuration file `configs/config-infdb-basedata-buildings.yml`. An example configuration is shown below:

```yaml title="configs/config-infdb-basedata-buildings.yml"
infdb-basedata-buildings:
    config-infdb: "config-infdb.yml" # only filename - change path in ".env" file "CONFIG_INFDB_PATH"
    logging:
        path: "infdb-basedata-buildings.log"
        level: "INFO" # ERROR, WARNING, INFO, DEBUG
    hosts:
        postgres:
            user: None
            password: None
            db: None
            host: None
            exposed_port: None
            epsg: None # 3035 (Europe)
    data:
        input_schema: opendata  # (1)
        output_schema: basedata # (2)
        census_building_type_resolution_label: 1km  # 1km, 100m # (3)
        census_building_type_resolution_meters: 1000  # 1000, 100
        random_seed: 0.98   # (4)
```

1. Input Schema - Opendata: Contains preloaded data from Zensus, LOD2, openmeteo that is required for processing basedata-buildings and generating the basedata schema.
2. Output Scehma - Basedata: Contains the post processed buildings-related data from base-data buildings.
3. The original Zensus 2022 data is defined for a 100m by 100m and a 1km by 1km scale. This option allows the user to recalibrate or choose the base-data processing based on either the 100m or 1km scale.
The **1km scale offers data that is more complete** as less information is hidden due to privacy concerns. The **100m scale could enable better accuracy for processed building information**, provided that only minimal data is obscured or hidden.
1km scale is more suitable for rural or less densely populated cities, whereas a 100m scale would make more sense for urban/densely populated cities, as less information will be hidden due to privacy concerns.
4. Set a random seed for reproducibility.
Since some of the functions of base-data buildings involve stochastic assignment of certain variables (e.g. Fill construction year), this seed assignment allows users to reproduce identical results for multiple runs of base-data buildings.

## Run Single AGS
To run the tool for a single AGS, you can use the bash script `tools/tools.sh`:
```bash
bash tools/tools.sh -t infdb-basedata-buildings AGS
```
## Run Multiple AGS
The `tools.py` script allows you to run a profile or a single tool for multiple AGS in parallel. The script uses the `uv` to manage the python packages and dependencies.
```bash
# Single Tool
uv run python3 tools/tools.py -t infdb-basedata-buildings [-a AGS1,AGS2,... -n NUM_WORKERS -c]
```
More details about the parameters can be found in the [Tools](../index.md) section.


## Construction-period source

The default remains census-based assignment. To use imported building-level age
probabilities, set these values in the root `.env`:

```dotenv
BUILDINGS_CONSTRUCTION_YEAR_SOURCE=synthetic
SYNTHETIC_DB_SCHEMA=synthetic_building_energy
```

First configure and run the [Zenodo importer](../synthetic-building-import.md):

```bash
bash infdb.sh import --synthetic-only # existing BKG/LoD2 source data
bash tools/tools.sh -t infdb-basedata-buildings 09185149
```

For a fresh source import, use `bash infdb.sh import --synthetic` instead of
`--synthetic-only`. The rest of the base-data pipeline still needs its normal input
tables. The importer alone does not run the base-data tool.

Stage 09 joins `temp_buildings.objectid` to the imported `lod2_id`, samples from the
eight building-specific probabilities with the existing seed, then applies census
fallback only to unmatched buildings. Period labels remain compatible with RO-heat.
The run logs synthetic/census/unresolved counts and records the selected source,
prediction schema, dataset versions, and seed in its existing changelog entry.

YAML alternatives under `infdb-basedata-buildings.data` are:

```yaml
construction_year_source: synthetic # default: census
synthetic_schema: synthetic_building_energy
```

Environment settings take precedence. Remove the corresponding environment
variables to use YAML values. Synthetic mode requires valid imported predictions
for the AGS; missing/invalid input fails explicitly. Census mode does not require
a prediction table. Set `BUILDINGS_CONSTRUCTION_YEAR_SOURCE=census` to revert.

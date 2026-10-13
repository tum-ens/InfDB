# Process data

## Prequires
- Docker
- Have database set up with open data (see `tools/infdb-import`)


### Source Code
- The folder contains source code to create three tables in the `pylovo_input`:
  - `configs` configuration files
  - `sql` sql files to run
  - `src` python source files
  - `main.py` entry point


### Process data
Paths in .env
```yml
CONFIG_INFDB_PATH=../../configs/  # Path to the configs directory of infDB
```
Settings in configs/config-preprocessor.yml
```bash
    # on linux and macos
    bash run.sh up
```

### Shared TABULA catalogue
`00_tabula_elements.sql` creates `{output_schema}.tabula_elements` once from
the three TABULA source tables in `{input_schema}`. It contains all building
types and age ranges, independently of AGS, with one row per material layer
(excluding doors, as in RO-Heat). A transaction-scoped advisory lock coordinates
parallel AGS workers; later runs leave the existing catalogue unchanged.
If TABULA sources are missing, creation is skipped and retried on a later run.

The catalogue preserves raw TABULA units, including `heat_capac` in kJ/(kg K).
Any conversion to EUReCA units belongs in the RO-Heat adapter, not in this table.
RO-Heat uses the catalogue in its configured input schema and falls back to the
original `opendata` join when the catalogue is absent.

After replacing TABULA source data, drop only the catalogue and rerun basedata
before starting RO-Heat (use the configured output schema):
```sql
DROP TABLE basedata.tabula_elements;
```

### Resetting tables / basedata-schema
To remove the tables created by infdb-basedata-buildings, run the following command:
```SQL
DELETE FROM public.databasechangelog WHERE labels like '%infdb-basedata-buildings%';
```
Then, the next run of infdb-basedata-buildings triggers liquibase to drop the basedata-schema and recreate all tables, index and constraints.

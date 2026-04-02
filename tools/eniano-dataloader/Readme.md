# eniano-dataloader

## Table of Contents

- [Overview](#overview)
- [Features](#features)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [Configuration](#configuration)
- [Usage](#usage)
- [Output](#output)
- [Troubleshooting](#troubleshooting)
- [License and Citation](#license-and-citation)
- [Contact](#contact)

## Overview

**eniano-dataloader** imports the following datasets into the infDB database:

1. **MaStR** – Marktstammdatenregister (German energy plant registry): bulk import of XML exports from the BNetzA open-data portal into PostgreSQL, with XSD-based schema inference. The MaStR bulk export is approximately 60 GB of XML data. A full import can take a while.
2. **PFA** – Plattform für Abwärme (waste heat potential platform): downloads the BfEE Excel table on every run, aggregates waste heat potentials per postal code (PLZ), joins postal code area geometries, and writes the result as a spatial table with JSONB detail records.

Both datasets land in the `eniano_dataloader` schema. Each importer can be enabled or disabled independently via config.


## Prerequisites

- infDB instance running (see [infDB documentation](https://infdb.readthedocs.io/))
- Docker and Docker Compose installed
- PLZ geometry table in the input schema (see `data.input_schema` / `pfa.plz_source_table`)


## Configuration

### Configuration File

Edit `configs/config-eniano-dataloader.yml` with your settings.

### Configuration Options

```yaml
eniano-dataloader:
    config-infdb: "config-infdb.yml"
    logging:
        path: "eniano-dataloader.log"
        level: "INFO"         # ERROR, WARNING, INFO, DEBUG
    hosts:
        postgres:
            user: None        # None = use values from config-infdb.yml
            password: None
            db: None
            host: None
            exposed_port: None
            epsg: None
    data:
        input_schema: opendata
        output_schema: eniano_dataloader
    datasets:
        mastr:
            enabled: true
        pfa:
            enabled: true
    mastr:
        # --- Import parameters ---
        max_records_per_xml: null          # null = all records
        table_limit: null                  # null = all tables
        table_filter_patterns:             # null or empty list = all tables
            - EinheitenSolar
            - Marktakteure
        # If true, all columns are created as nullable regardless of the XSD definition.
        # If false, NOT NULL constraints from the XSD are enforced — rows with missing
        # required fields will cause that XML batch to fail (entire file skipped).
        ignore_not_null_constraints: true
        # Re-download and re-import if last successful import is older than this many days.
        # Set to 0 to always re-download on every run.
        reload_period_days: 28
        # Delete extracted XML/XSD files after successful import
        delete_xml_after_import: true
        delete_mastr_zip_after_import: false
        # --- Paths ---
        base_dir: ./mastr_data
        temp_dir: ./mastr_data/temp
        # --- Download ---
        docs_zip_url: "https://..."
        download_page_url: "https://..."
        download_url_prefix: "https://..."
    pfa:
        output_table: pfa_aggregiert
        # Any table with a plz column and a geometry column can be used here
        plz_source_table: postcodes_germany
        landing_page_url: "https://..."
        landing_page_version_pattern: "pfa_datentabelle_excel.xlsx?__blob=publicationFile&amp;v="
        download_url_base: "https://..."
        excel_filename_template: "pfa_datentabelle_excel_v{version}.xlsx"
        excel_sheet: "Abwärmepotentiale"
```

**Key Configuration Parameters:**

| Parameter | Description | Default |
|-----------|-------------|---------|
| `datasets.mastr.enabled` | Run MaStR importer | `true` |
| `datasets.pfa.enabled` | Run PFA importer | `true` |
| `mastr.reload_period_days` | Skip MaStR re-download if last import is within this many days; `0` = always reload | `28` |
| `mastr.table_filter_patterns` | Glob patterns to limit MaStR tables imported | `[EinheitenSolar, Marktakteure]` |
| `mastr.max_records_per_xml` | Cap records per XML file (for testing) | `null` |


## Usage

### Run the Tool

```bash
docker compose -f tools/eniano-dataloader/compose.yml up
```

## Output

### Database Tables

Data is written to the following database tables:

- `eniano_dataloader.<mastr_table_name>`: One table per MaStR XML entity (e.g. `einheitensolar`, `marktakteure`), schema inferred from XSD
- `eniano_dataloader.pfa_aggregiert`: PLZ-aggregated waste heat potentials with PostGIS geometry and JSONB detail records

### Local Files

```
mastr_data/
├── Gesamtdatenexport_*.zip     # MaStR bulk export (kept if delete_mastr_zip_after_import: false)
├── xsd/                        # XSD schema files (re-downloaded together with the MaStR ZIP)
├── temp/                       # Temporary XML extraction directory (auto-cleaned on shutdown)
└── import_state.json           # MaStR import state (tracks last successful import date)

pfa_datentabelle_excel_v*.xlsx  # Downloaded BfEE Excel file (deleted after successful import)

```

## Troubleshooting

### Logging

```bash
# View container logs
docker compose -f tools/eniano-dataloader/compose.yml logs

# View application log file
cat eniano-dataloader.log
```

### Getting Help

1. Check the logs for error messages
2. Verify configuration settings
3. Ensure infDB is running and accessible
4. Review the [infDB documentation](https://infdb.readthedocs.io/)



**Part of the infDB ecosystem**: [https://infdb.readthedocs.io/](https://infdb.readthedocs.io/)

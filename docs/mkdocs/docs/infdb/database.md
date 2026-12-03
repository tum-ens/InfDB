---
icon: material/database-edit
---

# Database Structure
The InfDB database as service infdb-db is organized into multiple schemas to separate different types of data and functionalities:

- `public`: Default schema for extensions and general-purpose tables.
- `citydb`: Dedicated schema for 3DCityDB data.
- `opendata`: Imported open datasets in their raw format.
- `need`: Retrieved data from the NEED platform.
- `choose_a_name`: Each InfDB tool uses its own schema to store processed data, views, and functions.

## FDW requirements

Foreign Data Wrapper (FDW) access is intended to support lightweight downstream tools without duplicating large remote datasets locally. The current setup is limited to the `opendata` schema through `opendata_fdw`, which makes raw open datasets available to local tools, but it does not yet cover derived basedata products or the full `citydb` schema.

### Performance requirements

FDW-based processing is generally slower than local execution because remote queries must traverse the foreign connection and, depending on the dataset and query plan, may not benefit from local indexes or pushdown optimizations. In the reported Munich benchmark, FDW processing was slower than a local run even with PostGIS pushdown enabled:

- FDW without foreign PostGIS: 10 min 52.5 s
- FDW with PostGIS pushdown: 4 min 28.4 s
- Local run: 2 min 30.4 s

This shows that FDW access is suitable for accessibility and reuse, but not yet a performance-equivalent substitute for local processing for high-volume workflows.

### Data requirements

The current `opendata`-only FDW access is not sufficient for all downstream tools. In particular, the `citydb` schema is the most expensive data source and is essential for tools relying on 3D surface data and building-level geometry. Therefore, a `citydb` FDW should be added as a priority requirement. In addition, derived basedata tables should be exposed through FDW so downstream tools can consume them without recomputing results from remote raw data.

This creates a broader requirement for FDW coverage across the most relevant schemas:

- `opendata` via `opendata_fdw`
- `basedata` via `basedata_fdw`
- `citydb` via `citydb_fdw`

This allows tools to work with the right data layer while keeping the data source centralized and avoiding repeated recomputation.

## ERD Diagram
![alt text](erd.png)

<!-- ## Extensions
The following extensions are installed to enhance database capabilities:

- **PostGIS**: Adds support for geographic objects, enabling spatial queries and operations.
- **TimescaleDB**: Provides time-series data management with features like hypertables and continuous aggregates.
- **3DCityDB**: Manages 3D city models based on the CityGML standard.
- **pgRouting**: Offers routing and network analysis functionalities. -->

## Connection Details

By default, the database is accessible at:

-  **Host**: `localhost` (or `db` within Docker network)
-  **Port**: `5432` (internal) btw. `54328` (external) (or as configured in `.env`)
-  **User**: `postgres` (or as configured in `.env`)

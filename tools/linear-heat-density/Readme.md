# Residential linear heat density

The default RO-Heat/TABULA chain estimates residential-model annual heating demand.
Its result is `linear_heat_density.linear_heat_density.linear_heat_density_residential`,
in kWh/(m a). Demand outside this model, including commercial/industrial demand,
is not included. The result is not the complete heat density of all consumers.
The configured heat-demand input must supply residential-model energy in kWh.

Existing result tables are upgraded at initialization by renaming the old
`linear_heat_density` column to `linear_heat_density_residential`, preserving values
and PostgreSQL-tracked dependencies. The schema and table names remain unchanged.
Update external SQL/API/GIS consumers that explicitly refer to the old column name.
Dependent database views keep their own output names. If both old and new columns
exist, initialization fails instead of choosing between possibly different data.
The metadata change does not recalculate historical results or improve coverage.

The PostGIS regression tests use a disposable container without network, host ports
or persistent database volumes:
```bash
INFDB_SQL_TEST_IMAGE=postgis/postgis:17-3.5 python -B -m unittest discover -s tools/linear-heat-density/tests -v
```

# InfDB Dev Container Template

A reusable template for creating Docker-based development containers that interact with the InfDB infrastructure. This template provides a standardized structure for importing (eg. infdb-laoder) data,  processing tools (eg infdb-basedata), and analysis scripts (kwp) that work with the InfDB PostgreSQL/PostGIS database.

## Overview

This template enables you to:
- Quickly scaffold new InfDB tools with consistent structure
- Access InfDB database connections with pre-configured clients
- Run Python scripts with geospatial capabilities (GeoPandas, SQLAlchemy)
- Execute SQL scripts for database operations
- Develop with VS Code dev containers for debugging

## Workflow
Each tool in the InfDB infrastructure operates in its own isolated database schema, named after the tool itself. This schema isolation ensures that multiple developers can work independently without interfering with each other's data or processes.

### Schema Isolation

```
PostgreSQL Database (infdb)
│
├── Schema: infdb-import          # Data import tool
│   ├── Tables
│   ├── Views
│   └── Functions
│
├── Schema: infdb-basedata        # Base data processing
│   ├── Tables
│   ├── Views
│   └── Functions
│
├── Schema: kwp                   # Analysis scripts
│   ├── Tables
│   ├── Views
│   └── Functions
│
└── Schema: linear-heat-density         # Your new tool
   ├── Tables
   ├── Views
   └── Functions
```

The schema name is automatically configured from your tool name and available in SQL scripts via the `{output_schema}` template variable.

## Getting Started
### Run your tool

Prerequisites:
- [Docker Desktop](https://docs.docker.com/get-started/get-docker/) (or Docker Engine) installed
- Follow [development workflow instructions](#development-workflow) below
- Run commands from the repository root

**Option A — Docker Compose:**
Start tool
```bash
docker compose -f tools/linear-heat-density/compose.yml up
```

**Option B — VS Code Dev Containers:**
1. Open created tool folder in [*Visual Studio Code*](https://code.visualstudio.com/download): File → → Open Folder... → `tools/linear-heat-density`
2. Install the “Dev Containers” extension
3. Press F1 → “Dev Containers: Reopen in Container”
4. Run and debug (F5) with breakpoints in Python

**Hint**: If there is an error on startup while building since dev container already exists by using **Option A**, then delete it before manually:
```bash
# Remove docker
docker compose -f tools/linear-heat-density/compose.yml down
```

## Project Structure

```
linear-heat-density/
├── src/                                    # Python source modules
│   └── demo.py                             # Example database operations
│   └── template.py                         # Template python file for your own code
├── sql/                                    # SQL scripts (alphabetical order)
│   └── 00_cleanup.sql                      # Schema initialization
│   └── 01_template.sql                     # Template sql file for your own code
├── configs/                                # Configuration files
│   └── config-linear-heat-density.yml            # Tool-specific config
├── main.py                                 # Entry point - starts here
├── pyproject.toml                          # Python dependencies
├── compose.yml                             # Docker Compose definition
├── create_new_tool.yml                     # Creates new tool based on infdb-template
├── Dockerfile                              # Docker image build
├── .env                                    # Environment variables
├── Readme_template.md                      # Readme for tool users
└── Readme.md                               # Readme for tool developers
```

### Key Files

#### `main.py`
Entry point that:
- Initializes InfDB client (Sets up logging, database connections, etc.)
- Executes your business logic

#### `src/demo.py`
Example functions showing:
- SQL script execution with InfDB
- Database queries with InfDB client
- Direct SQLAlchemy connections
- GeoPandas spatial data integration

#### `sql/*.sql`
SQL scripts for database operations:
- Execute in alphabetical order (use prefixes: `01_`, `02_`)
- Support template variables like `{output_schema}`, `{input_schema}`
- Useful for schema setup, transformations, indexes

#### `pyproject.toml`
Python project configuration:
- Package dependencies
- Python version requirements
- Build system configuration

#### `compose.yml`
Docker Compose service definition:
- Container configuration
- Volume mounts
- Network settings
- Environment variables

### Development Workflow

1. **Define tool name:**
   - Think of a tool name
   - Use kebab-case naming convention as for example "linear-heat-density" 

2. **Create Dev Container:**
   ```bash
   # Replace linear-heat-density
   bash tools/_infdb-template/create_new_tool.sh linear-heat-density
   ```

5. **Add dependencies:**
   - Add needed package into **dependencies** in `tools/linear-heat-density/pyproject.toml`.
   - Run `uv sync` in order to update virtual environment with new packages or (re-start) docker via `docker compose -f tools/linear-heat-density/compose.yml up`

6. **Implement your code:**
   - **Python:** Add your code to `src/`
   - **SQL:** Add your scripts to `sql/` - We recommend adding numbers according to the execution order (executed in alphabetical order)
   - **Execution:** Start your added python code btw. sql scripts in `main.py`. The sql files can be easily executed as shown in `src/demo.py`. This spllting ensures clarity and easy overview what is executed.

7. **Document your code:**
   - Add docstrings and comments to your code
   - Update Readme_template.md for user of your tool

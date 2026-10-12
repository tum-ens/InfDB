# Python Package PyInfDB
This guide explains how to use the `PyInfDB` python package to interact with your InfDB instance.

## Structure
The `PyInfDB` package consists of a superior class InfDB based on the internal classes InDBConfig, InfDBClient, InfDBLogger and InfDBIO as shown in the following figure:
![alt text](pyinfdb.png)
For database access, the user only interacts with the superior InfDB class, the internal classes are not directly accessible. This abstraction ensures the python interface is consistent despite changes in the internal structure of the package.
It provides functions for database access, configuration management, logging and data handling. The central idea is to provide standard methods to interact with InfDB in order to simplify the interaction with InfDB.

For separate address fields, use the [address comparison helpers](address.md) from `pyinfdb.address`.

## Installation
PyInfDB is available on [PyPI](https://pypi.org/project/pyinfdb/) and can be installed via uv pip for example:
```bash
uv pip install pyinfdb
```

Existing code should replace `import infdb` and `from infdb ...` with `import pyinfdb`
and `from pyinfdb ...`. The `pyinfdb` distribution includes a deprecated `infdb`
compatibility shim for the root import and the `client`, `config`, `infdb` and
`logger` submodules. These imports re-export the same objects and emit a
`DeprecationWarning`. Dependencies must use the distribution name `pyinfdb`;
the shim does not provide a separate `infdb` distribution.

For development, the local package remains in `src/infdb_package`. After updating
dependencies, regenerate local `uv.lock` files with `uv lock` in the repository
root and the affected watcher workspaces when network access and their configured
local source paths are available.
Lockfiles are ignored by this repository and are not included in this change.

## Quick Start
The typical workflow involves three steps:

1.  **Configuration**: Define via YAML or environment file.
2.  **Initialize InfDB**: Create an instance of the `InfDB` class.
3.  **Usage**: Use the instance to get a database connection and log messages.

### 1. Configuration
The InfDB class uses system environment variables and YAML configuration files to load the database credentials, settings and parameters. If no path is given, no configuration will be loaded and the configuration will rely solely on environment variables. Otherwise, the configuration file path needs to be given as the argument `config_path` while initializing the InfDB class. A typical config file (e.g., `configs/config-my-tool.yml`) looks like this:
```yaml title="config-my-tool.yml"
my-tool:
  hosts:
    postgres:
      host: "None"          #(1)
      exposed_port: "None"  #(1)
      user: "None"          #(1)
      password: "None"      #(1)
      db: "None"            #(1)
      epsg: "None"          #(1)
  logging:
    level: INFO             #(2)
    path: logs/my_tool.log
```

1. Replace with the corresponding database value, or keep the string `"None"` to use the environment variable. YAML `null` is not a fallback marker.
2. Set logging level: `ERROR`, `WARNING`, `INFO`, `DEBUG`.

The top-level key must match `tool_name`. Database values belong under `hosts.postgres`, using `exposed_port` for the port and `db` for the database name. Explicit YAML values override environment values; the string `"None"` keeps the environment value. All six `SERVICES_POSTGRES_*` variables shown below must be set even when YAML provides overrides, because the loader reads the environment first.

Environment variables can be set directly in the system environment or exported from a `.env` file. PyInfDB does not load `.env` files automatically. Save the following excerpt as `.env` in your working directory alongside `configs/`.
```bash title=".env"
# ==============================================================================
# POSTGRESQL DATABASE (Db Service)
# ==============================================================================
# Profile: db

# Database name
SERVICES_POSTGRES_DB=infdb

# Database credentials
SERVICES_POSTGRES_USER=infdb_user
SERVICES_POSTGRES_PASSWORD=infdb

# Host:Port address from which a container is able to reach the Postgres database
SERVICES_POSTGRES_HOST=host.docker.internal
SERVICES_POSTGRES_EXPOSED_PORT=54328

# EPSG code for spatial reference system (25832 = ETRS89 / UTM zone 32N)
SERVICES_POSTGRES_EPSG=25832
```

### 2. Initialization
If using the `.env` file above, export its variables in Bash before starting Python. Run the Python example below from this same shell and working directory. Source only a trusted file containing shell-compatible assignments; quote values containing spaces or shell metacharacters.

```bash
set -a
. ./.env
set +a
```

Import `pyinfdb` and initialize the `InfDB` class. You must provide a `tool_name` matching the YAML section. Without `config_path`, database configuration relies solely on environment variables.

```python
from pyinfdb import InfDB

infdb = InfDB(tool_name="my-tool", config_path="configs/config-my-tool.yml") #(1)
log = infdb.get_logger()
```

1. Load the configuration file shown above. Omit `config_path` to use environment variables for database configuration.

### 3. Usage
Here are some examples of how to use the `InfDB` instance to get a database connection and log messages.

```python
log.info("Starting processing...")
try:
    with infdb.connect() as client: #(1)
        
        rows = client.execute_query("SELECT * FROM my_table LIMIT 5") #(2)
        for row in rows:
            log.debug(row)
            
        client.execute_sql_file("scripts/setup_schema.sql") # (3)
except Exception as e:
    log.error(f"An error occurred: {e}")
```

1. Uses the credentials and connection parameters from the YAML configuration file or system environment variables to establish a connection to the database.
2. Execute a SQL query and log the results.
3. Execute a SQL script from a file.

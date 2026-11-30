---
icon: material/rocket-launch
---
# Deployment :material-rocket-launch:

The InfDB platform is designed for easy deployment using provided bash scripts that abstract complex Docker Compose commands.

!!! warning "Prerequisite"
    Ensure that **Docker** and **Docker Compose** are installed and running on your system.

## Management Commands

### Start InfDB
To start the configured InfDB services:

```bash
bash infdb.sh start
```

!!! info "Persistence"
    InfDB services will continue running in the background until manually stopped, even if the terminal is closed.

## Data Import

To import data into a running InfDB, or to import again after changing `configs/config-infdb-import.yml`:

```bash
bash infdb.sh import
```

The command starts the selected services in the background, waits until the database accepts connections, runs **infdb-import** in the foreground and returns its exit code.

To run the import as part of every start, set `INFDB_IMPORT_ON_START=true` in `.env` (default `false`). A plain `bash infdb.sh start` then behaves like `bash infdb.sh import`: it creates `configs/config-infdb-import.yml` from its template if missing, starts the other services, runs the import once and fails if the import fails. Since every start imports again, switch it on for the first start of a new installation or when the data should always be refreshed. `bash infdb.sh start` with arguments ignores the setting.

### Stop InfDB
To stop all running services **without** deleting data:

```bash
bash infdb.sh stop
```

### Remove InfDB
To stop services **and** delete all stored data (reset):

```bash
bash infdb.sh remove PROFILE_NAME
```
PROFILE_NAME can be one of the following, depending on your setup:

- `db` (database container and database volume)
- `import` (importer container; the shared external `infdb-import-data` cache volume is preserved)
- `*` (all services and database volumes)

!!! danger "Data Loss"
    This command will permanently remove all data stored in the database volumes.

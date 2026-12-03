---
icon: material/database
---

# infdb-db :material-database:

The core service **infdb-db** hosts **PostgreSQL 18** (`timescale/timescaledb-ha:pg18`) with **PostGIS**, **TimescaleDB**, **pgRouting**, and **3DCityDB 5.1.4** (`citydb` schema), serving as the central database within the platform. It handles data storage, retrieval, and management for all connected services and tools.

## Configuration

The system configuration is managed via environment variables:

```bash title=".env"
# ==============================================================================
# SERVICE ACTIVATION
# ==============================================================================
# Select profiles to activate
COMPOSE_PROFILES=db,...  # (1)

# ==============================================================================
# POSTGRESQL DATABASE (DB Service)
# ==============================================================================
# Profile: db

# Database name
SERVICES_POSTGRES_DB=infdb  # (2)

# Database credentials
SERVICES_POSTGRES_USER=infdb_user   # (3)
SERVICES_POSTGRES_PASSWORD=infdb    # (4)

# Host:Port address from which a container is able to reach the Postgres database
SERVICES_POSTGRES_HOST=host.docker.internal # (5)
SERVICES_POSTGRES_EXPOSED_PORT=54328    # (6)

# EPSG code for spatial reference system (25832 = ETRS89 / UTM zone 32N)
SERVICES_POSTGRES_EPSG=25832    # (7)
```

1.  **Activate database service**: The `db` profile must be included to start the database.
2.  **Database name**: The name of the base PostgreSQL database.
3.  **User**: The admin user for the PostgreSQL database.
4.  **Password**: The admin password for the PostgreSQL database.
5.  **Host**: Internal parameter for Docker networking (usually `host.docker.internal`).
6.  **Port**: The port exposed to the host machine for communicating with other applications.
7.  **EPSG**: The default coordinate reference system (CRS) for the database.

## Optional logins for FDW and tools

By default the database has one login, the administrator `SERVICES_POSTGRES_USER`, which all services and tools use. Two additional logins with restricted rights can be switched on:

```bash title=".env"
SERVICES_POSTGRES_ROLES_ENABLED=true    # (1)
SERVICES_POSTGRES_FDW_USER=central_reader   # (2)
SERVICES_POSTGRES_FDW_PASSWORD=<secret>
SERVICES_POSTGRES_FDW_SCHEMAS=          # (3)
SERVICES_POSTGRES_TOOL_USER=tool_runner     # (4)
SERVICES_POSTGRES_TOOL_PASSWORD=<secret>
SERVICES_POSTGRES_TOOL_SCHEMAS=basedata,ro_heat     # (5)
```

1.  **Switch**: `false` (default) creates no logins and changes no rights.
2.  **FDW login**: may read all tables in `opendata` and `citydb` (plus `citydb_pkg` functions), including tables created later by the administrator, and nothing else by default. Use it as `fdw.central_db.user`/`password` in `configs/config-infdb-import.yml` of instances that read this database as their central database.
3.  **FDW extra schemas**: optional comma-separated additional schemas (e.g. `basedata`) that the FDW login may read (read-only). Set `SERVICES_POSTGRES_FDW_SCHEMAS=basedata` if your FDW consumer maps `basedata` in `fdw.schemas`, or leave `basedata` commented out in `fdw.schemas`. If `tool_user` also writes to that schema, list it in `SERVICES_POSTGRES_TOOL_SCHEMAS` as well so the tool login owns or can write the schema.
4.  **Tool login**: may read `opendata` and `citydb` (plus `citydb_pkg` functions), create schemas (tools create their output schemas themselves and own them) and add runs to `public.changelog`. Both optional logins also have PostGIS out-of-DB rasters and GDAL drivers disabled at the role level.
5.  **Tool schemas**: comma-separated schemas (existing or pre-created) which the tool login may read and write. `opendata`, `public` and the 3DCityDB schemas are not allowed.

A login is created only if its user name is set; it then needs a password. The administrator cannot be used as one of these logins, and an existing role with elevated rights (superuser, create role, create database, replication) is refused. The setup runs in one transaction, checks that protected schemas (`public`, `opendata`, `citydb`, `citydb_pkg`, configured FDW schemas, and `"$user"` schemas) do not retain effective `CREATE` privileges (for example from legacy `PUBLIC` grants on upgraded clusters), and can be repeated: it updates passwords and grants and revokes `CREATE` on protected schemas from the optional logins, while never removing logins. Revoking other legacy rights stays a manual administrator task (for example `REVOKE CREATE ON SCHEMA public FROM PUBLIC;`).

On a fresh PostgreSQL 18 database volume, `020_init-3dcitydb.sh` enables `postgis` and `pgrouting`, `025_init-changelog.sh` creates `public.changelog` and `public.fn_begin_changelog()`, and `030_init-roles.sh` configures the optional logins automatically (subsequent imports keep `public.changelog` and its grants intact). For an existing database, rebuild the image once, recreate the container with the updated `.env` values, and run `030_init-roles.sh` once:

```bash
docker compose build postgres
./infdb.sh start
docker compose exec postgres bash /docker-entrypoint-initdb.d/030_init-roles.sh
```

The tool login cannot alter or drop tables owned by the administrator. Outputs that tools created with the administrator login before need a change of owner or a fresh run of the tool with the tool login.

## Upgrading from PostgreSQL 17 to PostgreSQL 18

PostgreSQL major versions are not binary-compatible on disk. Starting the PostgreSQL 18 container against an existing PostgreSQL 17 Docker volume (`${BASE_NAME}-db-data`) is blocked by the container startup guard (`infdb-entrypoint.sh`) with exit code `64` and a migration hint so existing data is never modified. Because `compose.yml` uses `restart: unless-stopped`, run `bash infdb.sh stop` if you hit the guard so Docker does not keep retrying.

### Recommended Migration Steps (Side-by-Side, Keeping PG17 as Rollback)

Do **not** delete your PostgreSQL 17 volume until you have restored and verified the new PostgreSQL 18 database.

1. **Quiesce writers and back up while PostgreSQL 17 is still running** (if you already pulled the PG18 update and hit the startup guard, first run `bash infdb.sh stop` and temporarily restart PG17 via `INFDB_DB_IMAGE=infdb/db:latest bash infdb.sh start` if the local PG17 image is still cached, or check out the previous commit before backing up):
   ```bash
   # Optional: back up custom roles/grants (if you created roles beyond the default user)
   docker compose exec -T postgres bash -lc 'pg_dumpall --globals-only -U "$POSTGRES_USER"' > infdb_pg17_globals.sql

   # Back up the database in custom format
   docker compose exec -T postgres bash -lc 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -F c' > infdb_pg17_backup.dump

   # Verify the archive is readable before proceeding
   docker compose exec -T postgres pg_restore --list < infdb_pg17_backup.dump | head -n 20
   ```
2. **Stop PostgreSQL 17 and point `.env` to a fresh volume** (set a new `BASE_NAME`, e.g. `BASE_NAME=infdb-pg18`, which preserves the old `${OLD_BASE_NAME}-db-data` volume untouched as a rollback and initializes a fresh empty PostgreSQL 18 + 3DCityDB 5.1.4 database):
   ```bash
   bash infdb.sh stop
   # Edit BASE_NAME in .env to a new name, e.g. BASE_NAME=infdb-pg18
   ```
3. **Start InfDB with the PostgreSQL 18 images** (`services/infdb-db/compose.yml` and `services/infdb-import/compose.yml` use the `:pg18` tags `infdb/db:pg18` and `infdb/infdb-import:pg18`, so `infdb.sh start` / `infdb.sh import` build them automatically on first run instead of reusing an old `:latest` PostgreSQL 17 image):
   ```bash
   bash infdb.sh start
   # Optional: pre-build both images explicitly before starting
   # docker build -t infdb/db:pg18 services/infdb-db
   # docker build -t infdb/infdb-import:pg18 services/infdb-import
   ```
   Wait until PostgreSQL 18 finishes initializing 3DCityDB 5.1.4 and accepts TCP connections (verify via `docker compose exec -T postgres bash -lc 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version(), (SELECT version FROM citydb_pkg.citydb_version())"'`).
4. **Restore your data** — choose the path that matches your data:
   - **Standard InfDB workflow (recommended for 3DCityDB + source tables):** Re-import `opendata` / `citydb` via `bash infdb.sh import` and rerun tools on the clean PostgreSQL 18 / 3DCityDB 5.1.4 instance.
   - **Selective restore of non-hypertable schemas** (restore custom globals first if you backed them up; if your PG17 tool outputs reference `public.changelog(id)`, restore the `public.changelog` data **and** its `SEQUENCE SET` TOC entry before restoring dependent schemas so foreign-key checks and sequence state match the archive; use a TOC list excluding pre-created `SCHEMA` statements when `SERVICES_POSTGRES_ROLES_ENABLED=true` already initialized `basedata`, then re-run `030_init-roles.sh` so tool/FDW grants and ownership apply cleanly):
     ```bash
     # Optional: restore custom roles first
     docker compose exec -T postgres bash -lc 'psql -U "$POSTGRES_USER" -d postgres' < infdb_pg17_globals.sql

     # Copy the archive into the container once so pg_restore can read both TOC (-L /dev/stdin) and dump
     docker compose cp infdb_pg17_backup.dump postgres:/var/tmp/infdb_pg17_backup.dump

     # 1. Restore public.changelog rows + archived SEQUENCE SET entry first
     docker compose exec -T postgres pg_restore --list /var/tmp/infdb_pg17_backup.dump \
       | grep -E 'TABLE DATA public changelog|SEQUENCE SET public changelog_id_seq' > changelog.toc
     docker compose exec -T postgres bash -lc \
       'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --no-owner --no-acl -L /dev/stdin /var/tmp/infdb_pg17_backup.dump' \
       < changelog.toc

     # 2. Restore non-hypertable schemas atomically (omit pre-existing SCHEMA entries if roles.sql pre-created them)
     docker compose exec -T postgres pg_restore --list -n basedata -n linear_heat_density /var/tmp/infdb_pg17_backup.dump \
       | grep -vE '^[0-9]+; [0-9]+ [0-9]+ SCHEMA - (basedata|linear_heat_density) ' > schemas.toc
     docker compose exec -T postgres bash -lc \
       'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE SCHEMA IF NOT EXISTS basedata; CREATE SCHEMA IF NOT EXISTS linear_heat_density;"'
     docker compose exec -T postgres bash -lc \
       'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --no-owner --no-acl -L /dev/stdin /var/tmp/infdb_pg17_backup.dump' \
       < schemas.toc
     docker compose exec -T -u root postgres rm -f /var/tmp/infdb_pg17_backup.dump

     # 3. Re-apply optional roles/grants if roles are enabled (note: --no-owner leaves restored
     #    tables owned by $POSTGRES_USER; transfer ownership explicitly with ALTER TABLE ... OWNER TO
     #    if a restricted SERVICES_POSTGRES_TOOL_USER needs DDL ownership on restored schemas)
     docker compose exec -T postgres bash -lc 'bash /docker-entrypoint-initdb.d/030_init-roles.sh'
     ```
   - **TimescaleDB hypertables (`openmeteo`, `ro_heat` time series):** Note that selective `-n <schema>` restores omit hypertable chunk data stored in `_timescaledb_internal`. To migrate existing hypertables rather than re-importing/regenerating them, follow the [TimescaleDB logical backup & restore procedure](https://www.tigerdata.com/docs/deploy/self-hosted/backup-and-restore/logical-backup) (`SELECT timescaledb_pre_restore();` before `pg_restore` and `SELECT timescaledb_post_restore();` afterwards on a matching TimescaleDB extension version).
5. **Retire the old PostgreSQL 17 volume** only after verifying queries and tool runs on PostgreSQL 18:
   ```bash
   docker volume rm "<OLD_BASE_NAME>-db-data"
   ```

## License
PostgreSQL is released under the [PostgreSQL License](https://opensource.org/license/postgresql), a liberal Open Source license, similar to the BSD or MIT licenses.

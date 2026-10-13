---
icon: material/database
---

# infdb-db :material-database:

The core service **infdb-db** hosts the PostgreSQL database with extensions for geospatial, time series and graph data, serving as the central database within the platform. It handles data storage, retrieval, and management, ensuring integrity and high availability for connected services and tools.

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

## Optional FDW and tool users

`SERVICES_POSTGRES_USER` remains the existing administrator (including its
superuser rights). Setup adds two `NOLOGIN` groups; it does not create another
administrator or change the credentials used by existing services.

| Role | Granted access |
| --- | --- |
| `infdb_fdw` | Database connection, schema usage and table/view SELECT in `opendata` |
| `infdb_tool` | Database connection; usage and object creation in `opendata` and configured tool schemas; table read/write, truncate, references and triggers; sequence usage/read/update |

Both groups have `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`, `NOREPLICATION`
and `NOBYPASSRLS`. No membership in the administrator role is granted.
The tool group also gets SELECT, INSERT and REFERENCES on an existing
`public.changelog` and USAGE on its sequence, because current tools log there.
The normal PostgreSQL PUBLIC permissions (including PostGIS functions and
metadata in `public`) remain in place. On an existing database, review any
additional PUBLIC grants or SECURITY DEFINER functions separately: group
grants cannot deny rights that those already provide.

Configure optional accounts in the root `.env`:

```dotenv
SERVICES_POSTGRES_FDW_USER=central_reader
SERVICES_POSTGRES_FDW_PASSWORD=
SERVICES_POSTGRES_TOOL_USER=tool_runner
SERVICES_POSTGRES_TOOL_PASSWORD=
SERVICES_POSTGRES_TOOL_SCHEMAS=basedata,ro_heat,pylovo
```

Supply your own nonempty passwords before enabling either user. Leaving both
the user and its password empty skips that account. A partial pair fails setup.
Schema names are comma-separated lowercase identifiers; `opendata` is always
included. Setup precreates the listed schemas without giving the tool user
database-wide CREATE rights. `public`, `citydb`, `citydb_pkg` and system schemas
cannot be included. Only list schemas needed by the selected tools.

Setup grants access to existing objects and sets
[default privileges](https://www.postgresql.org/docs/17/sql-alterdefaultprivileges.html)
for future tables/views and sequences created by the administrator, the tool
login and `infdb_tool` (when using SET ROLE). Default privileges depend on the
actual creator; membership alone does not apply another role's defaults.
If another account creates data, the administrator must configure its defaults
separately. FDW SELECT defaults apply only in `opendata`.

### Apply to a new or existing database

The init script runs after 3DCityDB installation on a **new volume**. Existing
volumes do not rerun init scripts automatically. After editing `.env`, rebuild
and recreate the service as needed, then run setup explicitly:

```bash
docker compose up -d --build postgres
docker compose exec postgres bash /docker-entrypoint-initdb.d/030_init-roles.sh
```

The script is transactional and repeatable. It updates the passwords of the
configured accounts. An unrelated existing account, an elevated account or
incompatible reserved group causes an error rather than being repurposed.
Emptying a user variable later does not delete or disable an existing account.
Removing schemas from the list does not revoke previously granted access.
Account removal and permission revocation remain administrator actions.

**Rerun setup after each current infdb-import run:** the importer drops and
recreates `opendata`, losing schema-specific grants/defaults, and recreates
`public.changelog`. Rerunning restores existing object grants and future
defaults. Do not remove the database volume to apply roles.

### Select credentials for tools and FDW

Optional account creation does not switch any client's connection. For a
selected tool, override `SERVICES_POSTGRES_USER` and
`SERVICES_POSTGRES_PASSWORD` in that tool's environment with the tool login
and its password, while retaining administrator credentials in the root `.env`.
Keep its YAML `hosts.postgres.user` and `password` at `None`; explicit YAML
values override the environment in the current PyInfDB implementation. Tool
services load different env files, so check the selected tool's `compose.yml`.

For FDW, create the reader **on the central database**. On the consuming
instance, set `infdb-import.fdw.central_db.user` and `.password` in
`configs/config-infdb-import.yml` to that central login and its password. The
current FDW code reads these YAML values directly; it does not substitute the
new environment variables there. Keep `foreign_schema: opendata` and
`read_only: true`. The central SQL grants enforce read-only table access;
the consumer's `read_only` setting alone does not restrict the remote account.
Existing user mappings are not updated automatically by CREATE IF NOT EXISTS;
an administrator must update/recreate a mapping when changing its credentials.

Read/write grants do not confer
[ownership rights](https://www.postgresql.org/docs/17/ddl-priv.html), such as
ALTER/DROP on tables or replacing functions owned by the administrator. Run
imports, FDW provisioning and extension installation as administrator. Tools
that need those operations, CityDB access or previously admin-owned output
objects require a separately reviewed migration. Preinstall pgrouting as
administrator when needed. This setup does not transfer object ownership or
make every existing tool pipeline runnable as an unprivileged user.

### VM verification (not part of the offline tests)

Use a disposable VM database, configure both optional accounts and
`SERVICES_POSTGRES_TOOL_SCHEMAS=basedata`, and execute setup twice. Both runs
must succeed with the same role memberships and grants; verify `\du`, `\dn+`
and `\ddp` in an administrator psql session. Try a missing password and an
admin username as optional login: both must fail with no partial SQL changes.

In that administrator session, test future defaults without retaining data:

```sql
BEGIN;
CREATE TABLE opendata.__role166_admin (id bigserial PRIMARY KEY);
CREATE TABLE basedata.__role166_admin (id bigserial PRIMARY KEY);
SELECT has_table_privilege('infdb_fdw', 'opendata.__role166_admin', 'SELECT'),
       has_table_privilege('infdb_tool', 'opendata.__role166_admin', 'INSERT');
-- Both true. FDW has no tool-schema SELECT or opendata INSERT:
SELECT has_table_privilege('infdb_fdw', 'basedata.__role166_admin', 'SELECT'),
       has_table_privilege('infdb_fdw', 'opendata.__role166_admin', 'INSERT');
-- Both false on the clean test database.
SET LOCAL ROLE tool_runner;
INSERT INTO opendata.__role166_admin DEFAULT VALUES;
CREATE TABLE opendata.__role166_tool (id bigserial PRIMARY KEY);
INSERT INTO opendata.__role166_tool DEFAULT VALUES;
CREATE TABLE basedata.__role166_tool (id bigserial PRIMARY KEY);
RESET ROLE;
SELECT has_table_privilege('infdb_fdw', 'opendata.__role166_tool', 'SELECT'),
       has_table_privilege('infdb_tool', 'basedata.__role166_tool', 'UPDATE');
-- Both true, also for objects created by the login rather than the group.
SET LOCAL ROLE central_reader;
SELECT * FROM opendata.__role166_tool;
ROLLBACK;
```

Substitute the configured usernames. In separate transactions, verify actual
permission errors for the FDW login's INSERT/CREATE in `opendata`, SELECT in
`basedata`/`citydb`, and for the tool login's CREATE ROLE/CREATE DATABASE.
Use real password-authenticated connections to verify both logins. Test an
existing table created before setup as well, then recreate `opendata` as admin
and rerun setup to confirm restoration. Finally test an FDW SELECT from a
consumer instance using the reader account; remote INSERT must be denied.

## License
PostgreSQL is released under the [PostgreSQL License](https://opensource.org/license/postgresql), a liberal Open Source license, similar to the BSD or MIT licenses.

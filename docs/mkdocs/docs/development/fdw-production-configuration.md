# Production FDW and stage configuration

The two-database setup used for local benchmarking is a development topology.
Production should use database service endpoints from its private network; do
not carry local host addresses or host-published development ports into the
production environment.

## Which database is which

- **Central/source database:** owns the imported InfDB source tables and the
  import-run revision metadata.
- **Linear/destination database:** hosts the `postgres_fdw` foreign-table
  definitions, versioned stage schemas, active-build pointers, and the linear
  workflow outputs.

The foreign tables are definitions and metadata; they do not copy source rows.
The stage preparer copies only the scoped relations needed by the selected AGS
and simulation year into build-specific schemas in the destination database.
Keep the source and destination roles separate. The FDW source account should
have read access to the mapped source schemas only.

## Which importer settings FDW needs

The `hosts.postgres` block in `configs/config-infdb-import.yml` is the
importer's destination database connection. Its `None` values are intentional
when the normal `config-infdb.yml`/`SERVICES_POSTGRES_*` configuration supplies
the destination endpoint. In production, configure those destination values
with the linear database's private DNS/service endpoint and credentials. The
dedicated FDW setup service uses `SERVICES_POSTGRES_*` to connect to that
destination, then uses `INFDB_FDW_CENTRAL_*` to configure the destination's
connection to the central source database.

WebDAV credentials are **not needed to install or use FDW**. They are only
needed when running the full importer with an enabled source that downloads
from WebDAV. In that case inject `WEBDAV_NEED_INTERNAL_USERNAME` and
`WEBDAV_NEED_INTERNAL_ACCESS_TOKEN` from the deployment secret manager; do not
put either credential in the YAML file or source control. The FDW-only setup
service does not need these credentials.

## Configure endpoints through deployment variables

The committed importer YAML template leaves the central FDW endpoint unset.
When FDW is enabled, `infdb_fdw_setup.py` requires the connection settings
below. Environment values override YAML values, and the password should come
from the deployment secret manager rather than a committed file.

Set `fdw.status: active` in the deployment's importer configuration to enable
the FDW setup step. Keep the committed template disabled until the deployment
provides the endpoint and credentials.

Use the new `infdb-fdw-setup` one-off service to create/update the FDW server and
foreign schemas without starting the data importer:

```bash
docker compose --env-file /path/to/production-infdb.env \
  -f services/infdb-import/compose.yml \
  --profile fdw-setup run --rm --build infdb-fdw-setup
```

Do not launch the broad `infdb-import` job merely to configure FDW. That job
continues into the import workflow, which drops and reloads local data schemas.
The dedicated FDW setup service only connects to the destination and configures
the foreign server, user mapping, and foreign schemas.

```dotenv
SERVICES_POSTGRES_HOST=<linear-database-private-dns>
SERVICES_POSTGRES_EXPOSED_PORT=5432
INFDB_FDW_CENTRAL_HOST=<central-database-private-dns>
INFDB_FDW_CENTRAL_PORT=5432
INFDB_FDW_CENTRAL_DB=infdb
INFDB_FDW_CENTRAL_USER=<read-only-fdw-role>
INFDB_FDW_CENTRAL_PASSWORD=<injected-secret>
```

For a full import that uses WebDAV, also provide these secrets:

```dotenv
WEBDAV_NEED_INTERNAL_USERNAME=<injected-username>
WEBDAV_NEED_INTERNAL_ACCESS_TOKEN=<injected-secret>
```

The FDW host is resolved by the destination PostgreSQL server/container, so it
must be reachable from that network. Its endpoint is the central source database
endpoint, not the destination endpoint. The `SERVICES_POSTGRES_*` endpoint is
for clients and tool containers connecting to the destination database.

The same host-side stage and promotion commands also need operator endpoints.
Set `INFDB_SOURCE_HOST`, `INFDB_SOURCE_PORT`, `INFDB_SOURCE_DB`, and
`INFDB_SOURCE_USER` for the source, plus `INFDB_DEST_HOST`, `INFDB_DEST_PORT`,
`INFDB_DEST_DB`, and `INFDB_DEST_USER` for the destination. Use private DNS and
the database service port for both. Supply `INFDB_SOURCE_PASSWORD` and
`INFDB_DEST_PASSWORD` through protected environment injection or a credential
file. For host-side `tools.py` runs, supply `INFDB_BENCHMARK_DB_PASSWORD` for
the destination connection. Do not add passwords to source control.

For production runs, set `INFDB_BENCHMARK_DB_HOST` to the destination's routable
private endpoint. `tools.py --use-active-stage` resolves the active build in
that destination database and passes the pinned stage schemas to its tool
containers. The container network must also resolve the destination through
`SERVICES_POSTGRES_HOST`.
Do not pass the development `--clean` option in production; it drops the shared
derived-output schemas (including `basedata`) before the run, which also removes
schema-level grants and default privileges configured via
`SERVICES_POSTGRES_FDW_SCHEMAS`. If `--clean` is used in development on a
database with optional roles enabled, re-run `services/infdb-db/030_init-roles.sh`
afterwards to restore FDW/tool privileges on recreated schemas.

## Local experiment settings

The `host.docker.internal` and host-published port settings in `.env.template`,
`compose.infdb-second.yml`, and [Two Local InfDB Instances](fdw-two-local-instances.md)
are for laptop experiments only. The stage, promotion, and cleanup CLIs no
longer silently assume those addresses; provide explicit endpoints or set the
`INFDB_SOURCE_*` and `INFDB_DEST_*` environment variables. For a production
deployment, use the deployment's private DNS endpoints in every connection
setting.

This repository has no production hostnames or deployment secret references, so
the placeholders above must be filled from the production infrastructure
configuration before enabling FDW there.

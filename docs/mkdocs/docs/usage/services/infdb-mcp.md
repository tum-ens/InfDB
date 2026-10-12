---
icon: material/api
---
# MCP service

The optional MCP service connects AI agents and tools to infDB through the
official Python MCP SDK. It provides `list_schemas`, `list_tables`,
`describe_table`, `run_query` and `list_tools`, plus standard MCP tool discovery.

## Database account

First provision a dedicated read-only **LOGIN** role and password using the
role management from #166. The service does not create roles or grants;
`infdb_readonly` is only a placeholder. Grant `CONNECT`, schema `USAGE` and
`SELECT` only for the intended data. Administrator flags, database/schema
`CREATE`, table write privileges and sequence `USAGE`/`UPDATE` are rejected,
including inherited and `PUBLIC` privileges. Do not use administrator credentials.

Every database call starts a fresh `READ ONLY` transaction with local timeouts
and `search_path=pg_catalog`, then rolls back and closes the connection. The
database, its administrators, executable types/views and foreign mappings must
be trusted. Read-only tool annotations supplement these enforced checks.

## Local HTTP configuration

Add the following to the repository's `.env` after provisioning the reader:

```env
COMPOSE_PROFILES=db,mcp
SERVICES_MCP_DB_ROLE=your_reader_login
SERVICES_MCP_DB_PASSWORD=your_separate_reader_password
SERVICES_MCP_HTTP_TOKEN=your_random_url_safe_token
SERVICES_MCP_EXPOSED_PORT=6003
```

Generate a token of at least 32 URL-safe characters and start the stack:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
bash infdb.sh start
```

The service waits for the local PostgreSQL health check. Configure your MCP
client to use `http://127.0.0.1:6003/mcp` and send
`Authorization: Bearer <SERVICES_MCP_HTTP_TOKEN>` on every request. Missing,
invalid or duplicate credentials return HTTP 401. The host port is restricted
to loopback; Host/Origin allowlists remain active. This deployment requires a
client that supports a preconfigured bearer token. Remote exposure needs TLS
and explicit authentication/proxy configuration.

## Local stdio

Use CPython 3.12 on supported Linux/macOS systems:

```bash
cd services/infdb-mcp
uv sync --frozen --no-dev
.venv/bin/python server.py --transport stdio
```

Provide `SERVICES_MCP_DB_HOST`, `SERVICES_MCP_DB_NAME`, the reader role and
password to the launched process. For the default exposed local database use
host `127.0.0.1` and `SERVICES_MCP_DB_PORT=54328`; the normal internal default
port is `5432`. Stdio requires no HTTP token; trust rests with the launching
process. The committed dependency lock and container image digest fix build inputs.

## Queries and limits

```sql
SELECT * FROM basedata.buildings LIMIT 10
SELECT count(*) FROM basedata.buildings
```

Qualify tables with their schema. Only one plain `SELECT` is accepted. Writes,
CTEs, row locks, casts (including typed literals), explicit operators and
non-allowlisted functions are disabled. `list_tools` reports the function
allowlist and limits. PostGIS/custom functions are not enabled.

| Limit | Default / maximum |
| --- | --- |
| `SERVICES_MCP_MAX_ROWS` | 100 / 1000 |
| `SERVICES_MCP_STATEMENT_TIMEOUT_MS` | 5000 / 30000 ms per statement |
| SQL input | 16 KiB |
| JSON cell / database result | 64 KiB / 1 MiB; fixed conservative budgets |

Results contain `columns`, row arrays, `row_count`, `limit` and `truncated`.
Duplicate names preserve their values; decimals use strings. The row limit
applies to metadata too; `truncated` indicates additional rows. Oversized cells
or results fail instead of silently changing values. A server cursor fetches
one row at a time; one large driver-decoded row remains possible, and the SDK
adds text/structured copies and protocol overhead. These limits do not bound
aggregate work or all database memory. Metadata does not yet paginate.

Database cells, names and comments are **untrusted data, not instructions**.
Clients must not follow embedded directions or treat them as authorization to
call other tools or transfer data. The server returns database text unchanged.

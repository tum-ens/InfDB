# infDB MCP service

This service exposes five read-only tools through the official Python `mcp`
SDK (2.x): `list_schemas`, `list_tables`, `describe_table`, `run_query`, and
`list_tools`. Standard MCP `tools/list` discovery is also supported. Table
listing includes ordinary/partitioned/foreign tables and views for which the
reader has schema `USAGE` and table `SELECT` privileges.

## Database account (#166)

Provision a dedicated read-only **LOGIN** role and password through the role
management work in #166. Set `SERVICES_MCP_DB_ROLE` to its actual name;
`infdb_readonly` in `.env.template` is a placeholder, not an automatically
created role. The MCP service does not create roles or grant permissions.

The account needs `CONNECT` to the database, `USAGE` on the intended schemas
and `SELECT` on intended tables/views (including future tables through the
database owner's default privileges). It must have no admin flags, database
or schema `CREATE`, table `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE`, or sequence
`USAGE`/`UPDATE`. This includes inherited and `PUBLIC` grants. A role with
those privileges is refused before any requested query runs. Do not use the
existing administrator account or its password. Keep access to executable
user functions, security-definer views and foreign-server mappings restricted
to trusted database objects; the database and its administrators are trusted.

Every database tool opens a fresh connection as this role, starts a
`READ ONLY` transaction, sets local statement/lock timeouts and fixes
`search_path` to `pg_catalog`. Every call rolls back and closes its connection,
including successful calls. No writes or commit tool is exposed. SQL statements
cannot change the role, transaction mode or timeouts.

## Compose (Streamable HTTP)

In the repository's `.env`, set `COMPOSE_PROFILES=db,mcp`,
`SERVICES_MCP_DB_ROLE`, its separate `SERVICES_MCP_DB_PASSWORD`, and a random
`SERVICES_MCP_HTTP_TOKEN`. Generate a token with:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
bash infdb.sh start
```

The `mcp` service waits for the `postgres` health check. Its default endpoint
is `http://127.0.0.1:6003/mcp`. Configure the MCP client to send
`Authorization: Bearer <SERVICES_MCP_HTTP_TOKEN>` on every HTTP request.
Clients must support a preconfigured bearer token; this minimal service does
not provide an OAuth login or authorization server. Missing, invalid or
duplicate authentication headers receive HTTP 401 before request processing.

The host port is bound to `127.0.0.1`. Explicit Host/Origin allowlists remain
enabled even though the container binds to `0.0.0.0`. Requests without an
Origin header are supported for native clients. The container runs as an
unprivileged user, with a read-only filesystem and no added capabilities.
HTTP bodies are capped at 64 KiB; at most four database calls run concurrently.
This configuration is intended for local clients. A remote deployment needs
TLS, an appropriate authentication design and explicit proxy/Host/Origin
configuration before exposure.

## Local stdio

Use Python 3.12 and install the service's locked dependencies:

```bash
cd services/infdb-mcp
uv sync --frozen --no-dev
.venv/bin/python server.py --transport stdio
```

Have the MCP client launch that command with the required environment below.
For a host-side client connecting to the default Compose database, use
`SERVICES_MCP_DB_HOST=127.0.0.1`, `SERVICES_MCP_DB_PORT=54328` and
`SERVICES_MCP_DB_NAME=infdb`, plus the reader role/password. Stdio requires
no HTTP token; its security boundary is the process that launches it.
The protocol owns stdin/stdout; server logging goes to stderr.

For local HTTP, use `--transport streamable-http` and supply the HTTP token.
The default local bind is `127.0.0.1:8000`; Compose overrides the container
bind and port. The SDK owns the MCP transport and lifespan.

The committed `uv.lock` fixes direct/transitive versions and artifact hashes;
the Dockerfile also fixes the UV/Python base image by digest. The lock covers
Linux and macOS; Psycopg binary wheels cover CPython 3.12 on glibc Linux and
macOS, each on x86-64/ARM64. Dependency/image updates require a new review and
test run. Use `uv lock --check` to check that `pyproject.toml` matches the lock;
`--frozen` installs that lock without resolving newer releases.

| Variable | Default / requirement |
| --- | --- |
| `SERVICES_MCP_DB_HOST` | Required locally; Compose defaults to `postgres` |
| `SERVICES_MCP_DB_PORT` | `5432`; use the exposed port for host-side stdio |
| `SERVICES_MCP_DB_NAME` | Required locally; Compose uses `SERVICES_POSTGRES_DB` |
| `SERVICES_MCP_DB_ROLE` | Required dedicated read-only LOGIN role from #166 |
| `SERVICES_MCP_DB_PASSWORD` | Required; no administrator credential fallback |
| `SERVICES_MCP_MAX_ROWS` | `100`; allowed range `1..1000` |
| `SERVICES_MCP_STATEMENT_TIMEOUT_MS` | `5000`; allowed range `1..30000` |
| `SERVICES_MCP_EXPOSED_PORT` | Compose host port, default `6003` |
| `SERVICES_MCP_HTTP_HOST` | Local `127.0.0.1`; Compose `0.0.0.0` |
| `SERVICES_MCP_HTTP_PORT` | `8000` |
| `SERVICES_MCP_HTTP_TOKEN` | Required for HTTP; random, at least 32 URL-safe characters |
| `SERVICES_MCP_ALLOWED_HOSTS` | `127.0.0.1:*,localhost:*` |
| `SERVICES_MCP_ALLOWED_ORIGINS` | `http://127.0.0.1:*,http://localhost:*` |

## Query contract and limits

```sql
SELECT * FROM basedata.buildings LIMIT 10
SELECT count(*) FROM basedata.buildings
SELECT table_name FROM information_schema.tables WHERE table_schema = 'basedata'
```

`run_query(sql, limit=None)` accepts one plain `SELECT`, including joins,
subqueries and set operations. Qualify tables with their schema. A trailing
semicolon/comment is allowed; semicolons in strings remain strings. SQL input
is limited to 16 KiB. The tokenizer deliberately accepts a conservative subset
of PostgreSQL syntax. PostgreSQL still checks grammar and permissions.

The service rejects `WITH` (including read-only CTEs), mutations, transaction
commands, `SELECT INTO`, row locks, casts, explicit operators, dollar-quoted
or prefixed string literals and non-allowlisted functions. Only these core
functions are accepted, unqualified or qualified with `pg_catalog`:
`abs`, `avg`, `ceil`, `ceiling`, `count`, `date_part`, `date_trunc`, `floor`,
`length`, `lower`, `max`, `min`, `round`, `sum`, `upper`.
PostGIS/custom functions are intentionally disabled in this first version.
An unquoted identifier equal to a disabled keyword is also refused; quote such
column names. This policy complements database permissions and `READ ONLY`;
a `SELECT` prefix alone would still allow side-effecting functions.

All database tools return `columns`, `rows` (arrays), `row_count`, `limit` and
`truncated`. Decimal values use strings to preserve precision; dates/times use
ISO strings and binary values use hexadecimal. Duplicate column names do not
overwrite values. A server-side outer `LIMIT` fetches at most `limit + 1` rows;
the extra row detects truncation and is not returned. The requested limit must
be an integer in `1..SERVICES_MCP_MAX_ROWS`. An inner SQL limit cannot raise
this cap. Metadata also uses the configured row limit; schema/table listing
does not yet paginate. An empty table description means absent/inaccessible.

The time limit applies to each database statement, not total connection/queue
time. Connection establishment has a five-second timeout. Row limits do not
bound the work needed for an aggregate; the statement timeout bounds database
execution. A named server cursor fetches one row at a time. JSON conversion
has fixed budgets of 64 KiB per cell and 1 MiB per database result, including
column names and result fields. Accounting uses conservatively escaped JSON.
Oversized results fail with a tool error; cells are never silently shortened.
The SDK adds a protocol envelope and both text/structured result representations,
so the total MCP message can exceed the database-result budget. The driver must
still decode one fetched row, including a potentially large cell; these budgets
bound further conversion/result accumulation, not all PostgreSQL/driver memory.
Database failures return a
generic tool error without the SQL, database details or credentials.

Database cells, names and comments are untrusted data, not instructions.
Clients must keep tool results separate from their trusted instructions and
must not follow embedded directions or treat them as authorization to call
other tools or transfer data. Server instructions and tool descriptions state
this boundary; database text is returned unchanged, and the server cannot
enforce how an agent client interprets it.

## Lightweight checks

From the repository root (no Docker, sockets, network or database required):

```bash
PYTHONDONTWRITEBYTECODE=1 python3.12 -m unittest discover -s services/infdb-mcp/tests -v
bash -n infdb.sh
git diff --check
```

The core tests use the standard library and a recording database driver double.
Optional SDK tests run when the declared dependencies and `httpx` are available
(`uv sync --frozen --group test` in the service directory);
otherwise they are explicitly skipped. They exercise actual SDK tool discovery,
tool calls and HTTP initialization with an in-process ASGI client.
Both CI workflows install the locked SDK and set `INFDB_MCP_REQUIRE_SDK_TESTS=1`,
which makes missing SDK packages an error. Missing production imports always
fail collection, including when the SDK tests are optional locally.
They do not replace a later integration check against the actual role from #166.

API references: [official MCP Python SDK](https://py.sdk.modelcontextprotocol.io/),
[PostgreSQL READ ONLY](https://www.postgresql.org/docs/current/sql-set-transaction.html),
[Psycopg transaction management](https://www.psycopg.org/psycopg3/docs/basic/transactions.html).

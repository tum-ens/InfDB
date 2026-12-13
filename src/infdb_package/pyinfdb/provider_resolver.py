"""Provider resolver for scope-aware selection of data providers.

This module exposes resolve_providers(relation, scope, candidate_schemas, db_client)
which probes candidate schema tables for coverage of requested AGS (municipalities)
and returns a deterministic plan selecting or combining providers.

Note: This is a pragmatic runtime probe implementation. For production performance,
loaders should maintain a metadata coverage table that this resolver can consult
instead of probing table contents on every request.
"""

import datetime
from typing import Any, Dict, Iterable, List, Optional, Set


def _schema_provider(schema: str) -> str:
    """Classify a provider by an explicit schema convention.

    Staged schemas are materialized local providers. Legacy local schemas remain
    local providers, while foreign schemas are identified by the existing FDW
    naming convention.
    """
    if schema is None:
        return "unknown"
    s = schema.lower()
    if "_fdw" in s or s.endswith("fdw"):
        return "fdw"
    if s.endswith("_stage") or s.endswith("_staging") or "_stage_" in s:
        return "local_materialized"
    return "local"


def _format_in_clause_placeholders(n: int) -> str:
    return ", ".join(["%s"] * n) if n > 0 else "(NULL)"


# Metadata table helpers
METADATA_SCHEMA = "infdb_metadata"
METADATA_TABLE = "provider_coverage"


def create_coverage_table(db_client, *, create_schema: bool = True) -> None:
    """Create the metadata schema (when requested) and table if they don't exist."""
    create_schema_sql = f"CREATE SCHEMA IF NOT EXISTS {METADATA_SCHEMA};"
    create_table_sql = f"""
    CREATE TABLE IF NOT EXISTS {METADATA_SCHEMA}.{METADATA_TABLE} (
        provider_schema TEXT NOT NULL,
        relation_name TEXT NOT NULL,
        ags TEXT NOT NULL,
        updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
        provider_type TEXT NOT NULL DEFAULT 'local',
        source_snapshot TEXT,
        pipeline_version TEXT,
        estimated_bytes BIGINT,
        checksum TEXT,
        expires_at TIMESTAMP WITHOUT TIME ZONE
    );
    ALTER TABLE {METADATA_SCHEMA}.{METADATA_TABLE}
        ADD COLUMN IF NOT EXISTS provider_type TEXT NOT NULL DEFAULT 'local',
        ADD COLUMN IF NOT EXISTS source_snapshot TEXT,
        ADD COLUMN IF NOT EXISTS pipeline_version TEXT,
        ADD COLUMN IF NOT EXISTS estimated_bytes BIGINT,
        ADD COLUMN IF NOT EXISTS checksum TEXT,
        ADD COLUMN IF NOT EXISTS expires_at TIMESTAMP WITHOUT TIME ZONE;
    CREATE INDEX IF NOT EXISTS idx_{METADATA_TABLE}_provider_relation
        ON {METADATA_SCHEMA}.{METADATA_TABLE} (provider_schema, relation_name);
    """
    if create_schema:
        db_client.execute_query(create_schema_sql)
    db_client.execute_query(create_table_sql)


def _probe_coverage_metadata_access(db_client) -> tuple[bool, bool, bool]:
    """Read-only pg_catalog probe returning ``(schema_exists, table_exists, can_write)``.

    Queries ``pg_namespace`` and ``pg_class`` directly (avoiding ACL-throwing
    ``to_regclass`` lookups) and checks every required PostgreSQL privilege
    with separate ``AND`` predicates (since comma-separated lists in
    ``has_*_privilege`` are ANY-OF).
    """
    sql = """
    SELECT
        n.oid IS NOT NULL AS schema_exists,
        c.oid IS NOT NULL AS table_exists,
        CASE
            WHEN n.oid IS NULL THEN
                has_database_privilege(current_user, current_database(), 'CREATE')
            WHEN c.oid IS NULL THEN
                has_schema_privilege(current_user, n.oid, 'USAGE')
                AND has_schema_privilege(current_user, n.oid, 'CREATE')
            ELSE
                has_schema_privilege(current_user, n.oid, 'USAGE')
                AND has_table_privilege(current_user, c.oid, 'SELECT')
                AND has_table_privilege(current_user, c.oid, 'INSERT')
                AND has_table_privilege(current_user, c.oid, 'UPDATE')
                AND has_table_privilege(current_user, c.oid, 'DELETE')
        END AS can_write
    FROM (SELECT 1) AS _probe
    LEFT JOIN pg_catalog.pg_namespace n ON n.nspname = %s
    LEFT JOIN pg_catalog.pg_class c
           ON c.relnamespace = n.oid
          AND c.relname = %s
          AND c.relkind IN ('r', 'p');
    """
    try:
        rows = db_client.execute_query(sql, (METADATA_SCHEMA, METADATA_TABLE))
        if rows and rows[0] and len(rows[0]) >= 3:
            return bool(rows[0][0]), bool(rows[0][1]), bool(rows[0][2])
        return False, False, False
    except Exception:
        return False, False, False


def can_write_coverage_metadata(db_client) -> bool:
    """Read-only catalog check: may the current role write coverage metadata? Fail-safe False."""
    _, _, can_write = _probe_coverage_metadata_access(db_client)
    return can_write


def try_refresh_coverage_metadata(db_client, input_schemas: Iterable[str], logger) -> bool:
    """Refresh coverage metadata if the role may write it; skip quietly otherwise."""
    schema_exists, table_exists, can_write = _probe_coverage_metadata_access(db_client)
    if not can_write:
        logger.info(
            "Skipping coverage metadata refresh: current database role does not have write privileges on %s.%s",
            METADATA_SCHEMA,
            METADATA_TABLE,
        )
        return False
    schemas = list(input_schemas)
    try:
        if not table_exists:
            create_coverage_table(db_client, create_schema=not schema_exists)
        for schema in schemas:
            refresh_coverage_for_schema(schema, None, db_client)
        logger.info("Refreshed coverage metadata for schemas: %s", schemas)
        return True
    except Exception as e:
        logger.warning("Failed to refresh coverage metadata: %s", e)
        return False


def refresh_coverage_for_schema(
    schema: str, relation_list: Optional[List[str]], db_client, ags_column: str = "ags"
) -> None:
    """Incrementally refresh coverage rows for relations in a schema.

    Behavior:
    - Discovers relations if relation_list is None.
    - Computes distinct AGS present in each relation.
    - Compares against metadata table and inserts only new AGS rows, deletes AGS that are no longer present,
      and updates the timestamp for AGS that remain.

    This incremental approach avoids full table re-inserts and reduces load on large tables.
    """
    # Discover relations if not provided: only include regular tables
    if relation_list is None:
        rows = db_client.execute_query(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r','p');",
            (schema,),
        )
        relation_list = [r[0] for r in rows]

    for relation in relation_list:
        # Check column exists
        try:
            col_check = db_client.execute_query(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema=%s AND table_name=%s AND column_name=%s;",
                (schema, relation, ags_column),
            )
            if not col_check:
                continue
        except Exception:
            continue

        # Collect distinct AGS (current)
        try:
            rows = db_client.execute_query(f"SELECT DISTINCT {ags_column} FROM {schema}.{relation};")
            current_ags = {str(r[0]) for r in rows if r and r[0] is not None}
        except Exception:
            # Do not wipe existing coverage metadata when probing the relation fails.
            continue

        # Fetch existing AGS from metadata
        try:
            rows = db_client.execute_query(
                f"SELECT ags FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema=%s AND relation_name=%s;",
                (schema, relation),
            )
            existing_ags = {str(r[0]) for r in rows}
        except Exception:
            continue

        to_insert = current_ags - existing_ags
        to_delete = existing_ags - current_ags
        to_update = current_ags & existing_ags

        now = datetime.datetime.utcnow()

        # Delete stale AGS
        if to_delete:
            placeholders = _format_in_clause_placeholders(len(to_delete))
            delete_params: tuple[Any, ...] = (schema, relation, *to_delete)
            sql = (
                f"DELETE FROM {METADATA_SCHEMA}.{METADATA_TABLE} "
                f"WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
            )
            db_client.execute_query(sql, delete_params)

        # Insert new AGS
        for ags in to_insert:
            db_client.execute_query(
                f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} "
                "(provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
                (schema, relation, ags, now),
            )

        # Update timestamps for existing AGS
        if to_update:
            placeholders = _format_in_clause_placeholders(len(to_update))
            update_params: tuple[Any, ...] = (now, schema, relation, *to_update)
            sql = (
                f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s "
                f"WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
            )
            db_client.execute_query(sql, update_params)


def _coverage_from_metadata(schema: str, relation: str, ags_list: List[str], db_client) -> Set[str]:
    """Return set of AGS covered by schema.relation according to metadata table."""
    try:
        placeholders = _format_in_clause_placeholders(len(ags_list))
        sql = (
            f"SELECT ags FROM {METADATA_SCHEMA}.{METADATA_TABLE} "
            f"WHERE provider_schema = %s AND relation_name = %s AND ags IN ({placeholders});"
        )
        rows = db_client.execute_query(sql, tuple([schema, relation] + ags_list))
        return {str(r[0]) for r in rows}
    except Exception:
        return set()


def record_ags(schema: str, relation: str, ags_list: List[str], db_client) -> None:
    """Record AGS loaded by a loader without removing existing metadata rows.

    This is a fast append/update operation suitable for incremental loader runs that
    produce new AGS coverage. It upserts entries and updates timestamps for the provided AGS.
    """
    if not ags_list:
        return
    create_coverage_table(db_client)
    now = datetime.datetime.utcnow()
    for ags in set(ags_list):
        try:
            # Insert or update timestamp if already present
            # Use a two-step approach to be compatible with psycopg2 without requiring ON CONFLICT
            # First try update; if 0 rows affected, insert.
            res = db_client.execute_query(
                f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s "
                "WHERE provider_schema=%s AND relation_name=%s AND ags=%s RETURNING 1;",
                (now, schema, relation, ags),
            )
            if not res:
                db_client.execute_query(
                    f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} "
                    "(provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
                    (schema, relation, ags, now),
                )
        except Exception:
            # Best-effort: ignore individual failures to avoid breaking loaders
            continue


def set_coverage_from_list(schema: str, relation: str, ags_list: List[str], db_client) -> None:
    """Synchronize metadata for a single relation to the provided AGS list.

    This function computes diffs against existing metadata and performs insert/delete/update
    operations accordingly. It avoids scanning the underlying table and is intended for
    loaders that know the set of AGS they loaded.
    """
    create_coverage_table(db_client)
    current_ags = set(map(str, ags_list or []))
    try:
        rows = db_client.execute_query(
            f"SELECT ags FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema=%s AND relation_name=%s;",
            (schema, relation),
        )
        existing_ags = {str(r[0]) for r in rows}
    except Exception:
        existing_ags = set()

    to_insert = current_ags - existing_ags
    to_delete = existing_ags - current_ags
    to_update = current_ags & existing_ags

    now = datetime.datetime.utcnow()

    # Delete stale AGS
    if to_delete:
        placeholders = _format_in_clause_placeholders(len(to_delete))
        delete_params: tuple[Any, ...] = (schema, relation, *to_delete)
        sql = (
            f"DELETE FROM {METADATA_SCHEMA}.{METADATA_TABLE} "
            f"WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
        )
        db_client.execute_query(sql, delete_params)

    # Insert new AGS
    for ags in to_insert:
        db_client.execute_query(
            f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} "
            "(provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
            (schema, relation, ags, now),
        )

    # Update timestamps for existing AGS
    if to_update:
        placeholders = _format_in_clause_placeholders(len(to_update))
        update_params: tuple[Any, ...] = (now, schema, relation, *to_update)
        sql = (
            f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s "
            f"WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
        )
        db_client.execute_query(sql, update_params)


# Column names that carry a municipality key (AGS), checked in this order.
AGS_COLUMN_CANDIDATES = ("ags", "gemeindeschluessel")

# Relation written by infdb-import that records which AGS a schema was imported for.
SCOPE_RELATION = "scope"


def _resolver_cache(db_client) -> Dict[Any, Any]:
    """Per-client cache so repeated probes across SQL files stay cheap."""
    cache = getattr(db_client, "_provider_resolver_cache", None)
    if cache is None:
        cache = {}
        try:
            db_client._provider_resolver_cache = cache
        except Exception:
            return {}
    return cache


def detect_ags_column(schema: str, relation: str, db_client, ags_column: str = "ags") -> Optional[str]:
    """Return the AGS-like column of schema.relation, or None if it has none."""
    cache = _resolver_cache(db_client)
    key = ("ags_column", schema, relation)
    if key in cache:
        return cache[key]

    candidates = [ags_column] + [c for c in AGS_COLUMN_CANDIDATES if c != ags_column]
    column = None
    try:
        rows = db_client.execute_query(
            "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s;",
            (schema, relation),
        )
        present = {str(r[0]) for r in rows}
        for candidate in candidates:
            if candidate in present:
                column = candidate
                break
    except Exception:
        column = None

    cache[key] = column
    return column


def schema_scope_ags(schema: str, db_client) -> Optional[Set[str]]:
    """Return the AGS a schema was imported for, read from <schema>.scope.

    Returns None when the schema has no scope relation, i.e. when its coverage
    cannot be determined this way.
    """
    cache = _resolver_cache(db_client)
    key = ("scope", schema)
    if key in cache:
        return cache[key]

    scope_ags: Optional[Set[str]] = None
    try:
        exists = db_client.execute_query(
            "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname=%s AND c.relname=%s AND c.relkind IN ('r','p','v','m','f');",
            (schema, SCOPE_RELATION),
        )
        if exists:
            rows = db_client.execute_query(f"SELECT DISTINCT ags FROM {schema}.{SCOPE_RELATION};")
            scope_ags = {str(r[0]) for r in rows if r and r[0] is not None}
    except Exception:
        scope_ags = None

    cache[key] = scope_ags
    return scope_ags


def _schemas_holding_relation(relation: str, candidate_schemas: List[str], db_client) -> Optional[Set[str]]:
    """Return which candidate schemas hold `relation`; None if it cannot be determined."""
    cache = _resolver_cache(db_client)
    key = ("relation_schemas", relation, tuple(candidate_schemas))
    if key in cache:
        return cache[key]

    found: Optional[Set[str]] = None
    try:
        placeholders = _format_in_clause_placeholders(len(candidate_schemas))
        rows = db_client.execute_query(
            "SELECT n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            f"WHERE c.relname=%s AND c.relkind IN ('r','p','v','m','f') AND n.nspname IN ({placeholders});",
            tuple([relation] + list(candidate_schemas)),
        )
        found = {str(r[0]) for r in rows} or None
    except Exception:
        found = None

    cache[key] = found
    return found


def _metadata_has_relation(schema: str, relation: str, db_client) -> bool:
    """True when the coverage table holds rows for this schema/relation pair.

    Coverage metadata is only authoritative for pairs it actually knows about;
    a schema that was never refreshed (e.g. a foreign-table schema) must still be
    probed instead of being treated as covering nothing.
    """
    cache = _resolver_cache(db_client)
    key = ("metadata_pair", schema, relation)
    if key in cache:
        return cache[key]

    try:
        rows = db_client.execute_query(
            f"SELECT 1 FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema=%s AND relation_name=%s LIMIT 1;",
            (schema, relation),
        )
        has_rows = bool(rows)
    except Exception:
        has_rows = False

    cache[key] = has_rows
    return has_rows


def _relation_coverage(
    schema: str,
    relation: str,
    ags_list: List[str],
    db_client,
    ags_column: str,
    use_metadata: bool,
) -> Optional[Set[str]]:
    """Return which of `ags_list` schema.relation provides, or None if undeterminable."""
    if use_metadata and _metadata_has_relation(schema, relation, db_client):
        return _coverage_from_metadata(schema, relation, ags_list, db_client)

    column = detect_ags_column(schema, relation, db_client, ags_column) or ags_column
    placeholders = _format_in_clause_placeholders(len(ags_list))
    sql = f"SELECT DISTINCT {column} FROM {schema}.{relation} WHERE {column} IN ({placeholders});"
    try:
        rows = db_client.execute_query(sql, tuple(ags_list))
    except Exception:
        # The relation carries no AGS column here - coverage is unknown, not empty.
        return None
    return {str(r[0]) for r in rows} if rows else set()


def resolve_providers(
    relation: str,
    scope: Optional[Dict[str, Any]],
    candidate_schemas: Iterable[str],
    db_client,
    ags_column: str = "ags",
) -> Dict[str, Any]:
    """
    Resolve which provider(s) should be used for a logical relation within the
    requested scope.

    Coverage of a schema is established in this order:
      1. the relation's own AGS column (from coverage metadata when that pair was
         refreshed, otherwise a scoped probe),
      2. the AGS the schema was imported for (<schema>.scope), for relations that
         carry no AGS column,
      3. unknown - the caller falls back to plain schema-priority resolution.
    """
    candidate_schemas = list(dict.fromkeys([s for s in (candidate_schemas or []) if s]))
    provider_rank = {"local_materialized": 0, "local": 1, "fdw": 2, "unknown": 3}
    candidate_schemas.sort(key=lambda schema: provider_rank.get(_schema_provider(schema), 3))

    # Legacy fallback: if no scope provided, resolve using existing schema-resolution
    if not scope or "ags" not in scope or not scope.get("ags"):
        # Attempt to reuse db_client.resolve_relation_schemas when available
        try:
            resolved = db_client.resolve_relation_schemas([relation], candidate_schemas)
            schema = resolved.get(relation)
            return {
                "relation": relation,
                "scope": scope,
                "mode": "legacy",
                "decisions": [{"schema": schema, "provider": _schema_provider(schema), "covers": set()}],
                "per_ags": {},
                "ags_columns": {},
            }
        except Exception:
            # Fallback: return empty plan
            return {
                "relation": relation,
                "scope": scope,
                "mode": "legacy",
                "decisions": [],
                "per_ags": {},
                "ags_columns": {},
            }

    ags_list = list(dict.fromkeys(scope.get("ags") or []))
    if not ags_list:
        return {
            "relation": relation,
            "scope": scope,
            "mode": "legacy",
            "decisions": [],
            "per_ags": {},
            "ags_columns": {},
        }

    # Check if metadata table exists
    use_metadata = False
    try:
        tbl_check = db_client.execute_query(
            "SELECT 1 FROM information_schema.tables WHERE table_schema=%s AND table_name=%s;",
            (METADATA_SCHEMA, METADATA_TABLE),
        )
        if tbl_check:
            use_metadata = True
    except Exception:
        use_metadata = False

    # Schemas that do not hold the relation at all can never provide it.
    holding_schemas = _schemas_holding_relation(relation, candidate_schemas, db_client)

    decisions = []
    schema_cover_map: Dict[str, Set[str]] = {}
    ags_columns: Dict[str, Optional[str]] = {}
    undetermined = []

    for schema in candidate_schemas:
        if holding_schemas is not None and schema not in holding_schemas:
            schema_cover_map[schema] = set()
            continue

        ags_columns[schema] = detect_ags_column(schema, relation, db_client, ags_column)
        covered = _relation_coverage(schema, relation, ags_list, db_client, ags_column, use_metadata)
        if covered is None:
            # No AGS column on the relation: fall back to the scope the schema was
            # imported for, so a partial local mirror is not preferred for AGS it
            # never received.
            scope_ags = schema_scope_ags(schema, db_client)
            covered = {a for a in ags_list if a in scope_ags} if scope_ags is not None else None
        if covered is None:
            undetermined.append(schema)
            covered = set()

        schema_cover_map[schema] = covered
        decisions.append({"schema": schema, "provider": _schema_provider(schema), "covers": covered})

    # Nothing could be determined: let the caller fall back to schema-priority order.
    if undetermined and not any(schema_cover_map.values()):
        return {
            "relation": relation,
            "scope": scope,
            "mode": "legacy",
            "decisions": decisions,
            "per_ags": {},
            "ags_columns": ags_columns,
        }

    # Compute per-AGS provider selection in candidate (priority) order, which already
    # puts the local schema ahead of remote ones.
    per_ags = {}
    for ags in ags_list:
        chosen = None
        for schema in candidate_schemas:
            if ags in schema_cover_map.get(schema, set()):
                chosen = schema
                break
        # If still not chosen, leave None (missing coverage)
        per_ags[ags] = chosen

    # Determine mode
    covered_ags = {a for s in schema_cover_map.values() for a in s}
    if all(ags in covered_ags for ags in ags_list):
        # Fully covered by at least some provider(s); but if a single schema covers all ags, choose single
        single_schema = None
        for schema, covers in schema_cover_map.items():
            if ags_list and set(ags_list).issubset(covers):
                single_schema = schema
                break
        if single_schema:
            mode = "single"
            decisions = [d for d in decisions if d["schema"] == single_schema]
        else:
            mode = "combined"
    else:
        # Partial coverage: combined but missing some AGS
        mode = "combined"

    return {
        "relation": relation,
        "scope": scope,
        "mode": mode,
        "decisions": decisions,
        "per_ags": per_ags,
        "ags_columns": ags_columns,
    }

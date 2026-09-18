"""Provider resolver for scope-aware selection of data providers.

This module exposes resolve_providers(relation, scope, candidate_schemas, db_client)
which probes candidate schema tables for coverage of requested AGS (municipalities)
and returns a deterministic plan selecting or combining providers.

Note: This is a pragmatic runtime probe implementation. For production performance,
loaders should maintain a metadata coverage table that this resolver can consult
instead of probing table contents on every request.
"""
from typing import Any, Dict, Iterable, List, Optional, Set
import datetime


def _schema_provider(schema: str) -> str:
    """Heuristic to name the provider type for a schema."""
    if schema is None:
        return "unknown"
    s = schema.lower()
    if "_fdw" in s or s.endswith("fdw"):
        return "fdw"
    return "local"


def _format_in_clause_placeholders(n: int) -> str:
    return ", ".join(["%s"] * n) if n > 0 else "(NULL)"


# Metadata table helpers
METADATA_SCHEMA = "infdb_metadata"
METADATA_TABLE = "provider_coverage"


def create_coverage_table(db_client) -> None:
    """Create the metadata schema/table if it doesn't exist."""
    create_schema_sql = f"CREATE SCHEMA IF NOT EXISTS {METADATA_SCHEMA};"
    create_table_sql = f"""
    CREATE TABLE IF NOT EXISTS {METADATA_SCHEMA}.{METADATA_TABLE} (
        provider_schema TEXT NOT NULL,
        relation_name TEXT NOT NULL,
        ags TEXT NOT NULL,
        updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_{METADATA_TABLE}_provider_relation ON {METADATA_SCHEMA}.{METADATA_TABLE} (provider_schema, relation_name);
    """
    db_client.execute_query(create_schema_sql)
    db_client.execute_query(create_table_sql)


def refresh_coverage_for_schema(schema: str, relation_list: Optional[List[str]], db_client, ags_column: str = "ags") -> None:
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
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind IN ('r','p');",
            (schema,),
        )
        relation_list = [r[0] for r in rows]

    for relation in relation_list:
        # Check column exists
        try:
            col_check = db_client.execute_query(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s AND column_name=%s;",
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
            current_ags = set()

        # Fetch existing AGS from metadata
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
            params = tuple([schema, relation] + list(to_delete))
            sql = f"DELETE FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
            db_client.execute_query(sql, params)

        # Insert new AGS
        for ags in to_insert:
            db_client.execute_query(
                f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} (provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
                (schema, relation, ags, now),
            )

        # Update timestamps for existing AGS
        if to_update:
            placeholders = _format_in_clause_placeholders(len(to_update))
            params = tuple([now, schema, relation] + list(to_update))
            sql = f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
            db_client.execute_query(sql, params)


def _coverage_from_metadata(schema: str, relation: str, ags_list: List[str], db_client) -> Set[str]:
    """Return set of AGS covered by schema.relation according to metadata table."""
    try:
        placeholders = _format_in_clause_placeholders(len(ags_list))
        sql = f"SELECT ags FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema = %s AND relation_name = %s AND ags IN ({placeholders});"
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
                f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s WHERE provider_schema=%s AND relation_name=%s AND ags=%s RETURNING 1;",
                (now, schema, relation, ags),
            )
            if not res:
                db_client.execute_query(
                    f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} (provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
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
        params = tuple([schema, relation] + list(to_delete))
        sql = f"DELETE FROM {METADATA_SCHEMA}.{METADATA_TABLE} WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
        db_client.execute_query(sql, params)

    # Insert new AGS
    for ags in to_insert:
        db_client.execute_query(
            f"INSERT INTO {METADATA_SCHEMA}.{METADATA_TABLE} (provider_schema, relation_name, ags, updated_at) VALUES (%s,%s,%s,%s);",
            (schema, relation, ags, now),
        )

    # Update timestamps for existing AGS
    if to_update:
        placeholders = _format_in_clause_placeholders(len(to_update))
        params = tuple([now, schema, relation] + list(to_update))
        sql = f"UPDATE {METADATA_SCHEMA}.{METADATA_TABLE} SET updated_at=%s WHERE provider_schema=%s AND relation_name=%s AND ags IN ({placeholders});"
        db_client.execute_query(sql, params)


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

    This function prefers metadata coverage when available. If metadata table
    does not exist or does not contain entries for the relation, it falls back
    to runtime probes.
    """
    candidate_schemas = list(dict.fromkeys([s for s in (candidate_schemas or []) if s]))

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
                "decisions": [
                    {"schema": schema, "provider": _schema_provider(schema), "covers": set()}
                ],
                "per_ags": {},
            }
        except Exception:
            # Fallback: return empty plan
            return {"relation": relation, "scope": scope, "mode": "legacy", "decisions": [], "per_ags": {}}

    ags_list = list(dict.fromkeys(scope.get("ags") or []))
    if not ags_list:
        return {"relation": relation, "scope": scope, "mode": "legacy", "decisions": [], "per_ags": {}}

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

    decisions = []
    schema_cover_map = {}

    for schema in candidate_schemas:
        if use_metadata:
            covered = _coverage_from_metadata(schema, relation, ags_list, db_client)
        else:
            placeholders = _format_in_clause_placeholders(len(ags_list))
            sql = f"SELECT DISTINCT {ags_column} FROM {schema}.{relation} WHERE {ags_column} IN ({placeholders});"
            try:
                rows = db_client.execute_query(sql, tuple(ags_list))
            except Exception:
                rows = []
            covered = {str(r[0]) for r in rows} if rows else set()
        schema_cover_map[schema] = covered
        decisions.append({"schema": schema, "provider": _schema_provider(schema), "covers": covered})

    # Compute per-AGS provider selection: prefer local coverage over fdw
    per_ags = {}
    for ags in ags_list:
        chosen = None
        # First pass: prefer local providers in candidate order
        for schema in candidate_schemas:
            if schema_cover_map.get(schema) and ags in schema_cover_map[schema] and _schema_provider(schema) == "local":
                chosen = schema
                break
        # Second pass: any provider that covers it
        if not chosen:
            for schema in candidate_schemas:
                if schema_cover_map.get(schema) and ags in schema_cover_map[schema]:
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
    }

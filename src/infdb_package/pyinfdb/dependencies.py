"""Read-only dependency resolution shared by importers and tools."""

from contextlib import nullcontext
from dataclasses import dataclass, replace
from typing import Dict, Optional, Tuple

from .source_resolution import SourceSchema, temp_view_name


class DependencyError(RuntimeError):
    """A task has no usable provider for a required input."""


def quote_identifier(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError("Dependency identifiers must be non-empty strings without NUL")
    return '"' + value.replace('"', '""') + '"'


@dataclass(frozen=True)
class Input:
    logical: str
    schema: str
    table: str
    columns: Tuple[str, ...] = ()
    nonempty: bool = True
    scope_column: Optional[str] = None
    patterns: Tuple[str, ...] = ()
    non_null: Tuple[str, ...] = ()
    optional: bool = False
    writable: bool = False
    values: Tuple[Tuple[str, str], ...] = ()
    window: Optional[Tuple[str, str, str]] = None


@dataclass(frozen=True)
class Binding:
    schema: str
    table: str
    kind: str

    @property
    def sql(self) -> str:
        return f"{quote_identifier(self.schema)}.{quote_identifier(self.table)}"


def scope_patterns(scope) -> Tuple[str, ...]:
    """Use the importer's AGS prefix semantics without interpolating SQL values."""
    if scope is None:
        return ()
    values = [scope] if isinstance(scope, str) else scope
    result = []
    for value in values:
        value = str(value).strip()
        if value:
            result.append(value if "%" in value or "_" in value else value + "%")
    return tuple(dict.fromkeys(result))


def probe(db, requirement: Input, schema: str) -> Binding:
    """Check relation kind, columns and usable rows, including each scope pattern.

    A matching row for a prefix is evidence of presence, not full spatial coverage.
    No DDL, copies, views or writes are performed, including for FDW providers.
    """
    relation = f"{quote_identifier(schema)}.{quote_identifier(requirement.table)}"
    rows = db.execute_query("SELECT relkind FROM pg_class WHERE oid = to_regclass(%s)", (relation,))
    if not rows:
        raise DependencyError("relation missing")
    relkind = rows[0][0]
    if relkind not in ("r", "p", "v", "m", "f"):
        raise DependencyError(f"unsupported relation kind {relkind}")
    if requirement.writable and relkind not in ("r", "p"):
        raise DependencyError("write input requires a local table")
    columns = db.execute_query(
        "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped",
        (relation,),
    )
    needed = set(requirement.columns + requirement.non_null)
    needed.update(column for column, _ in requirement.values)
    if requirement.scope_column:
        needed.add(requirement.scope_column)
    if requirement.window:
        needed.add(requirement.window[0])
    missing = sorted(needed - {row[0] for row in columns})
    if missing:
        raise DependencyError("columns missing: " + ", ".join(missing))

    def has_rows(extra="", params=()):
        conditions = [f"{quote_identifier(column)} IS NOT NULL" for column in requirement.non_null]
        if requirement.window:
            column, start, end = requirement.window
            conditions.append(f"{quote_identifier(column)} >= %s AND {quote_identifier(column)} < %s")
            params = (start, end) + params
        if extra:
            conditions.append(extra)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        result = db.execute_query(f"SELECT EXISTS (SELECT 1 FROM {relation}{where} LIMIT 1)", params)
        return bool(result and result[0][0])

    if requirement.nonempty and not has_rows():
        raise DependencyError("no usable rows")
    if requirement.patterns:
        if not requirement.scope_column:
            raise ValueError("Scope patterns require a scope column")
        for pattern in requirement.patterns:
            if not has_rows(f"{quote_identifier(requirement.scope_column)} LIKE %s", (pattern,)):
                raise DependencyError(f"no usable rows for scope {pattern}")
    for column, value in requirement.values:
        if not has_rows(f"{quote_identifier(column)} = %s", (value,)):
            raise DependencyError(f"no usable rows for {column}={value}")
    kind = "fdw" if relkind == "f" else "derived" if relkind in ("v", "m") else "local"
    return Binding(schema, requirement.table, kind)


def preflight(infdb, inputs, *, bindable=False, db=None, schema_bindings=None) -> Dict[str, Optional[Binding]]:
    """Resolve inputs in configured order and fail before task execution.

    Only consumers which actually use the returned bindings may enable fallback.
    Other consumers remain pinned to the schemas their SQL reads.
    """
    task = infdb.get_toolname()
    log = infdb.get_logger()
    configured = infdb.get_config_value([task, "dependencies", "providers"]) or {}
    if not isinstance(configured, dict):
        raise ValueError("dependencies.providers must be a mapping")
    inputs = tuple(inputs)
    # A shared config can contain contracts for other tasks; only consume our keys.
    bindings: Dict[str, Optional[Binding]] = {}
    failures = []
    with nullcontext(db) if db is not None else infdb.connect() as db:
        for item in inputs:
            if schema_bindings and not item.writable:
                # A logical-input override can keep a central catalogue physical
                # while other reads from the same schema use session-local views.
                selected = schema_bindings.get(item.logical, schema_bindings.get(item.schema))
                if selected is not None:
                    table = (
                        temp_view_name(selected.logical_schema + "." + item.table)
                        if isinstance(selected, SourceSchema)
                        else item.table
                    )
                    item = replace(item, schema=str(selected), table=table)
            configured_schemas = configured.get(item.logical)
            if configured_schemas is not None and (
                not isinstance(configured_schemas, list)
                or not configured_schemas
                or not all(isinstance(schema, str) and schema for schema in configured_schemas)
            ):
                raise ValueError(f"Invalid provider list for {item.logical}")
            schemas = None if schema_bindings else configured_schemas
            if schemas is None:
                schemas = [item.schema]
                if bindable and item.schema == "opendata":
                    schemas.append("opendata_fdw")
            if not isinstance(schemas, list) or not schemas or not all(isinstance(s, str) and s for s in schemas):
                raise ValueError(f"Invalid provider list for {item.logical}")
            if not bindable and schemas != [item.schema]:
                raise DependencyError(f"{task}: {item.logical} is pinned to {item.schema}; SQL binding not migrated")
            reasons = []
            bindings[item.logical] = None
            for schema in dict.fromkeys(schemas):
                try:
                    binding = probe(db, item, schema)
                except Exception as exc:
                    # Includes remote connection/permission failures; allow a fallback.
                    reasons.append(f"{schema}.{item.table}: {exc}")
                    continue
                bindings[item.logical] = binding
                log.info("Dependency %s: %s -> %s (%s)", task, item.logical, binding.sql, binding.kind)
                break
            if bindings[item.logical] is None:
                message = f"{task}: {item.logical}: " + "; ".join(reasons)
                if item.optional:
                    log.warning("Optional feature skipped: %s", message)
                else:
                    failures.append(message)
    if failures:
        raise DependencyError("Unresolved dependencies:\n" + "\n".join(failures))
    return bindings

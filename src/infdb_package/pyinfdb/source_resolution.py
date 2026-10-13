"""Scope-aware provider selection and SQL generation, independent of a DB driver."""

import hashlib
import math
import re

PROVIDER_PRIORITY = ("local", "fdw")


def identifier(value):
    return '"' + str(value).replace('"', '""') + '"'


def temp_view_name(relation):
    """Keep opendata names compatible; namespace other logical schemas in pg_temp."""
    source, name = relation.split(".", 1)
    value = name if source == "opendata" else relation
    if len(value.encode()) <= 63:
        return value
    prefix = value.encode()[:30].decode(errors="ignore")
    return prefix + "_" + hashlib.sha256(value.encode()).hexdigest()[:32]


class SourceSchema(str):
    """Connection-local schema handle for namespaced TEMP relations."""

    logical_schema: str

    def __new__(cls, logical_schema):
        value = super().__new__(cls, "pg_temp")
        value.logical_schema = logical_schema
        return value

    def table(self, relation):
        return f'"pg_temp".{identifier(temp_view_name(self.logical_schema + "." + relation))}'


def source_table(schema, relation):
    """Qualify an input from either a physical schema or a resolved schema handle."""
    if isinstance(schema, SourceSchema):
        return schema.table(relation)
    return f"{identifier(schema)}.{identifier(relation)}"


def format_source_sql(sql, params):
    """Expand {schema}.relation templates while retaining logical TEMP namespaces."""
    handles = {key: value for key, value in params.items() if isinstance(value, SourceSchema)}
    replacements = dict(params)
    for key in handles:
        replacements[key] = f"__infdb_source_{key}__"
    sql = sql.format(**replacements)
    for key, handle in handles.items():
        marker = replacements[key]
        pattern = re.escape(marker) + r'\.(?:"((?:[^"]|"")+)"|([a-zA-Z_][a-zA-Z0-9_$]*))'
        sql = re.sub(
            pattern,
            lambda match, handle=handle: handle.table(
                match[1].replace('""', '"') if match[1] is not None else match[2].lower()
            ),
            sql,
        )
        sql = sql.replace(marker, str(handle))
    return sql


def literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def provider_table(relation, schemas):
    """Accept legacy single-schema providers and schema-qualified logical names."""
    if isinstance(schemas, dict):
        schema, name = relation.split(".", 1)
        return f"{identifier(schemas[schema])}.{identifier(name)}"
    return f"{identifier(schemas)}.{identifier(relation)}"


def normalize_scope(scope):
    if scope is None:
        return ("*",)
    values = (scope,) if isinstance(scope, str) else tuple(scope)
    if not values or any(not re.fullmatch(r"[0-9]{8}", value) for value in values):
        raise ValueError("Resolver scope must contain concrete eight-digit municipality AGS codes")
    return tuple(sorted(set(values)))


def covers(coverage, ags):
    """Coverage is explicitly confirmed, never inferred from a table's name."""
    if not isinstance(coverage, (list, tuple)):
        raise ValueError("Provider coverage must be a list of AGS/SQL LIKE patterns")
    for pattern in coverage:
        if pattern == "*":
            return True
        if not isinstance(pattern, str) or not re.fullmatch(r"[0-9%_]+", pattern):
            raise ValueError(f"Invalid coverage pattern: {pattern!r}")
        expression = pattern.replace("%", ".*").replace("_", ".")
        if re.fullmatch(expression, ags):
            return True
    return False


def resolve_scopes(relation, scope, rule, usable, priority=PROVIDER_PRIORITY):
    """Assign each municipality to one ready provider; earlier priority wins."""
    scopes = normalize_scope(scope)
    if set(priority) != set(PROVIDER_PRIORITY) or len(priority) != 2:
        raise ValueError("Provider priority must contain local and fdw exactly once")
    if scopes == ("*",) and not rule.get("global", False):
        raise ValueError(f"{relation}: a concrete scope is required for a regional relation")
    if rule.get("global", False):
        for provider in priority:
            if (
                rule.get(f"{provider}_ready", True)
                and covers(rule.get(f"{provider}_coverage", []), "*")
                and all(ags in usable.get(provider, ()) for ags in scopes)
            ):
                return {provider: list(scopes)}
        raise ValueError(f"{relation}: no ready provider with confirmed global coverage")
    plan = {}
    for ags in scopes:
        for provider in priority:
            if (
                rule.get(f"{provider}_ready", True)
                and covers(rule.get(f"{provider}_coverage", []), ags)
                and ags in usable.get(provider, ())
            ):
                plan.setdefault(provider, []).append(ags)
                break
        else:
            raise ValueError(f"{relation}: no ready provider with confirmed coverage for {ags}")
    return {provider: plan[provider] for provider in priority if provider in plan}


def scope_predicate(relation, scopes, rules, schema, alias="t", boundaries=None, trail=()):
    """Filter a regional relation by AGS, geometry, or a scoped parent relation."""
    if relation in trail:
        raise ValueError(f"Cyclic scope reference: {relation}")
    rule = rules[relation]
    scope_values = ", ".join(literal(ags) for ags in scopes)
    column = rule.get("scope_column")
    if column:
        return f"{alias}.{identifier(column)} IN ({scope_values})"
    geometry = rule.get("geometry_column")
    if geometry:
        if boundaries is None:
            raise ValueError(f"{relation}: municipality boundaries are required")
        geom = f"{alias}.{identifier(geometry)}"
        buffer_m = rule.get("scope_buffer_m", 0)
        if (
            isinstance(buffer_m, bool)
            or not isinstance(buffer_m, (int, float))
            or not math.isfinite(buffer_m)
            or buffer_m < 0
        ):
            raise ValueError(f"{relation}: scope_buffer_m must be a finite nonnegative number")
        boundary_geom = "b.geom"
        if buffer_m:
            boundary_geom = f"ST_Buffer(ST_Transform(b.geom, 3035), {buffer_m})"
        return (
            f"EXISTS (SELECT 1 FROM {boundaries} b WHERE b.ags IN ({scope_values}) "
            f"AND ST_Intersects({geom}, ST_Transform({boundary_geom}, ST_SRID({geom}))))"
        )
    reference = rule.get("scope_reference")
    if reference:
        parent = reference["relation"]
        parent_alias = alias + "s"
        is_boundary = parent in ("bkg_vg5000_gem", "opendata.bkg_vg5000_gem")
        parent_relation = boundaries if is_boundary and boundaries else provider_table(parent, schema)
        predicate = (
            f"{parent_alias}.ags IN ({scope_values})"
            if is_boundary and boundaries
            else scope_predicate(parent, scopes, rules, schema, parent_alias, boundaries, trail + (relation,))
        )
        return (
            f"EXISTS (SELECT 1 FROM {parent_relation} {parent_alias} WHERE "
            f"{parent_alias}.{identifier(reference['reference_column'])} = "
            f"{alias}.{identifier(reference['column'])} AND {predicate})"
        )
    if rule.get("global", False):
        return "TRUE"
    raise ValueError(f"{relation}: scope_column, geometry_column or scope_reference is required")


def relation_query(relation, plan, rules, schemas, columns, boundaries=None):
    """Use identical named columns; suppress lower-priority spatial overlaps by key."""
    rule = rules[relation]
    providers = list(plan)
    first_columns = columns[providers[0]]
    for provider in providers[1:]:
        if dict(columns[provider]) != dict(first_columns):
            raise ValueError(f"{relation}: provider columns/types differ")
    # Repeated TEMP VIEW replacement must keep the same order when providers change.
    names = sorted(name for name, _ in first_columns)
    required = list(rule.get("id_columns", [])) + list(rule.get("keys", []))
    if any(name not in names for name in required):
        raise ValueError(f"{relation}: identity/key column is missing")
    if len(providers) > 1 and rule.get("global", False):
        raise ValueError(f"{relation}: global data must come from one provider")
    spatial_merge = len(providers) > 1 and rule.get("geometry_column")
    if spatial_merge and not rule.get("keys"):
        raise ValueError(f"{relation}: stable keys are required to merge spatial providers")
    queries = []
    for provider, scopes in plan.items():
        projection = []
        for name in names:
            column = f"t.{identifier(name)}"
            if provider == "fdw" and name in rule.get("id_columns", []):
                column = f"-{column}"
            projection.append(f"{column} AS {identifier(name)}")
        predicate = (
            "TRUE"
            if rule.get("global", False)
            else scope_predicate(relation, scopes, rules, schemas[provider], boundaries=boundaries)
        )
        if spatial_merge and queries:
            keys = " AND ".join(f"p.{identifier(key)} IS NOT DISTINCT FROM t.{identifier(key)}" for key in rule["keys"])
            predicate += f" AND NOT EXISTS (SELECT 1 FROM ({' UNION ALL '.join(queries)}) p WHERE {keys})"
        queries.append(
            f"SELECT {', '.join(projection)} FROM {provider_table(relation, schemas[provider])} t WHERE {predicate}"
        )
    return " UNION ALL ".join(queries)

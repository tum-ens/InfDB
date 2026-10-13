"""DB adapter for confirmed coverage and connection-local provider views."""

import json
import re

from .source_resolution import (
    PROVIDER_PRIORITY,
    SourceSchema,
    covers,
    identifier,
    normalize_scope,
    provider_table,
    relation_query,
    resolve_scopes,
    scope_predicate,
    temp_view_name,
)

CONFIG_TABLE = "public.infdb_source_config"


def resolver_options(fdw_config):
    mappings = fdw_config.get("foreign_schemas")
    if mappings is None:
        mappings = [
            {
                "foreign_schema": fdw_config.get("foreign_schema", "opendata"),
                "local_schema": fdw_config.get("local_schema", "opendata_fdw"),
                "source_schema": "opendata",
            }
        ]
    if not isinstance(mappings, list) or not mappings:
        raise ValueError("fdw.foreign_schemas must be a nonempty list of schema mappings")
    providers = {}
    targets = set()
    for mapping in mappings:
        if not isinstance(mapping, dict) or not {"foreign_schema", "local_schema"} <= mapping.keys():
            raise ValueError("Each FDW schema mapping requires foreign_schema and local_schema")
        foreign = mapping["foreign_schema"]
        target = mapping["local_schema"]
        source = mapping.get("source_schema", foreign)
        if any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z_][a-z0-9_]*", name) or len(name.encode()) > 63
            for name in (foreign, target, source)
        ):
            raise ValueError("FDW schema names must be lowercase SQL identifiers of at most 63 bytes")
        if (
            target in ("opendata", "basedata", "citydb", "citydb_pkg", "public", "information_schema")
            or target.startswith("pg_")
            or target == source
        ):
            raise ValueError("FDW must use a separate provider schema, normally <source>_fdw")
        if source in providers or target in targets:
            raise ValueError("FDW source and target schemas must be unique")
        providers[source] = {"local": source, "fdw": target, "foreign": foreign}
        targets.add(target)
    if targets & providers.keys():
        raise ValueError("FDW targets must not replace any local source schema")
    options = dict(fdw_config.get("resolver") or {})
    options["providers"] = providers
    # Keep the published #175 metadata shape for older opendata consumers.
    if "opendata" in providers:
        options["schemas"] = {p: providers["opendata"][p] for p in PROVIDER_PRIORITY}
    return options


def configure_source_resolver(db, options=None):
    """Publish only resolver metadata, never FDW credentials or opendata views."""
    if options is None:
        db.execute_query(f"DROP TABLE IF EXISTS {CONFIG_TABLE};")
        return
    db.execute_query(f"""
        CREATE TABLE IF NOT EXISTS {CONFIG_TABLE} (
            singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
            config jsonb NOT NULL
        );
    """)
    db.execute_query(
        f"""
        INSERT INTO {CONFIG_TABLE} (singleton, config) VALUES (true, %s::jsonb)
        ON CONFLICT (singleton) DO UPDATE SET config = EXCLUDED.config;
    """,
        (json.dumps(options),),
    )
    db.execute_query(f"GRANT SELECT ON {CONFIG_TABLE} TO PUBLIC;")


def prepare_source_views(db, relations, scope, local_schema="opendata", optional=()):
    """Return an input schema or handle for scoped TEMP views on this connection.

    Missing/disabled resolver metadata leaves the original access path unchanged.
    A sole local relation remains usable without a rule. Ambiguous or FDW-only
    relations require explicitly confirmed coverage. Optional missing inputs get
    no view; configured but incompatible inputs still fail before tool execution.
    """
    if not db.execute_query("SELECT to_regclass(%s);", (CONFIG_TABLE,))[0][0]:
        return local_schema
    rows = db.execute_query(f"SELECT config FROM {CONFIG_TABLE};")
    if not rows:
        return local_schema
    options = rows[0][0]
    providers = options.get("providers")
    if providers is None:
        legacy = options["schemas"]
        providers = {legacy["local"]: legacy}
    if local_schema not in providers:
        return local_schema
    schemas = {p: {source: mapping[p] for source, mapping in providers.items()} for p in PROVIDER_PRIORITY}

    def qualified(name, schema=local_schema):
        return name if "." in name else f"{schema}.{name}"

    rules = {}
    for name, configured in (options.get("relations") or {}).items():
        name = qualified(name, "opendata")
        rule = dict(configured)
        if rule.get("scope_reference"):
            reference = dict(rule["scope_reference"])
            reference["relation"] = qualified(reference["relation"], name.split(".", 1)[0])
            rule["scope_reference"] = reference
        rules[name] = rule
    configured_rules = set(rules)
    priority = options.get("priority", PROVIDER_PRIORITY)
    if set(priority) != set(PROVIDER_PRIORITY) or len(priority) != 2:
        raise ValueError("Provider priority must contain local and fdw exactly once")
    scopes = normalize_scope(scope)
    requested = {qualified(name) for name in relations}
    optional = {qualified(name) for name in optional}
    columns = {}

    def provider_columns(relation, provider):
        key = (relation, provider)
        if key not in columns:
            source, name = relation.split(".", 1)
            if source not in providers:
                columns[key] = []
                return []
            rows = db.execute_query(
                """
                SELECT a.attname, a.atttypid, a.atttypmod
                FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relname = %s
                  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum;
            """,
                (schemas[provider][source], name),
            )
            columns[key] = [(name, (oid, typmod)) for name, oid, typmod in rows]
        return columns[key]

    groups = {rules[name].get("group") for name in requested if name in rules} - {None}
    requested.update(name for name, rule in rules.items() if rule.get("group") in groups)
    for relation in sorted(requested):
        if relation not in rules:
            local = provider_columns(relation, "local")
            foreign = provider_columns(relation, "fdw")
            if local and not foreign:
                rules[relation] = {"global": True, "local_coverage": ["*"]}
            elif not local and not foreign and relation in optional:
                db.execute_query(f"DROP VIEW IF EXISTS pg_temp.{identifier(temp_view_name(relation))};")
                continue
            else:
                raise ValueError(f"{relation}: configure confirmed coverage in fdw.resolver.relations")

    weather = {"opendata.openmeteo_ts_metadata", "opendata.openmeteo_ts_data"}
    if requested & weather and any(name in configured_rules for name in weather):
        groups = {rules.get(name, {}).get("group") for name in weather}
        if None in groups or len(groups) != 1:
            raise ValueError("Open-Meteo metadata and data must declare the same provider group")
        for name, ids in (
            ("opendata.openmeteo_ts_metadata", ["id"]),
            ("opendata.openmeteo_ts_data", ["ts_metadata_id"]),
        ):
            if rules[name].get("id_columns") != ids:
                raise ValueError(f"{name}: declare id_columns={ids} to prevent cross-provider ID collisions")

    for relation in sorted(requested):
        if relation.split(".", 1)[1] != "bld2ts":
            continue
        mapping = rules.get(relation, {})
        if mapping.get("fdw_coverage"):
            if (
                not mapping.get("group")
                or any(rules.get(name, {}).get("group") != mapping["group"] for name in weather)
                or mapping.get("id_columns") != ["ts_metadata_id"]
            ):
                raise ValueError(
                    f"{relation}: foreign mappings require the weather group and id_columns=[ts_metadata_id]"
                )

    citydb = {"citydb.feature", "citydb.property"}
    if requested & citydb and any(rules.get(name, {}).get("fdw_coverage") for name in citydb):
        groups = {rules.get(name, {}).get("group") for name in citydb}
        if None in groups or len(groups) != 1:
            raise ValueError("CityDB feature and property must declare the same provider group")
        for name, column in (("citydb.feature", "id"), ("citydb.property", "feature_id")):
            if column not in rules[name].get("id_columns", []):
                raise ValueError(f"{name}: declare id_columns including {column} to preserve CityDB joins")

    def uses_boundaries(name, trail=()):
        if name in trail:
            raise ValueError(f"Cyclic scope reference: {name}")
        if name not in rules:
            raise ValueError(f"{name}: configure the scope_reference parent's resolver rule")
        rule = rules[name]
        reference = rule.get("scope_reference")
        if rule.get("geometry_column"):
            return True
        if reference:
            parent = reference["relation"]
            return parent == "opendata.bkg_vg5000_gem" or uses_boundaries(parent, trail + (name,))
        return False

    needs_boundaries = any(uses_boundaries(name) for name in requested if name in rules)
    if needs_boundaries and "opendata.bkg_vg5000_gem" not in requested:
        if "opendata" not in providers:
            raise ValueError("Spatial providers require the opendata boundary provider")
        prepare_source_views(db, ["bkg_vg5000_gem"], None, "opendata")
    boundaries = '"pg_temp"."bkg_vg5000_gem"' if needs_boundaries else None
    done = set()

    def ready(relation, provider, ags):
        rule = rules[relation]
        available = provider_columns(relation, provider)
        if not available:
            return False
        reference = rule.get("scope_reference")
        if reference and reference["relation"] != "opendata.bkg_vg5000_gem":
            if not provider_columns(reference["relation"], provider):
                return False
        for column in rule.get("id_columns", []):
            if dict(available).get(column, (None,))[0] not in (20, 21, 23):
                raise ValueError(f"{relation}.{column}: id_columns must be positive integer columns")
        # Optional enrichment may legitimately contain no rows in a covered scope.
        if rule.get("allow_empty", False):
            return True
        predicate = (
            "TRUE"
            if rule.get("global", False)
            else scope_predicate(relation, [ags], rules, schemas[provider], boundaries=boundaries)
        )
        table = provider_table(relation, schemas[provider])
        return bool(db.execute_query(f"SELECT EXISTS (SELECT 1 FROM {table} t WHERE {predicate});")[0][0])

    # Boundary views must exist before dependent readiness queries are run.
    for relation in sorted(requested, key=lambda name: (name != "opendata.bkg_vg5000_gem", name)):
        if relation in done or relation not in rules:
            continue
        rule = rules[relation]
        group = rule.get("group")
        members = sorted(
            name
            for name in requested
            if name in rules and (rules[name].get("group") == group if group else name == relation)
        )
        global_flags = {rules[name].get("global", False) for name in members}
        if len(global_flags) != 1:
            raise ValueError(f"{relation}: a provider group cannot mix global and regional coverage")
        group_scope = ("*",) if rule.get("global", False) else scopes
        usable = {provider: [] for provider in priority}
        for ags in group_scope:
            for provider in priority:
                if all(
                    rules[name].get(f"{provider}_ready", True)
                    and covers(rules[name].get(f"{provider}_coverage", []), ags)
                    for name in members
                ):
                    if all(ready(name, provider, ags) for name in members):
                        usable[provider].append(ags)
                        break
        effective_rule = {"global": rule.get("global", False), "local_coverage": ["*"], "fdw_coverage": ["*"]}
        try:
            plan = resolve_scopes(
                relation, None if rule.get("global", False) else scope, effective_rule, usable, priority
            )
        except ValueError:
            if not all(name in optional for name in members):
                raise
            for name in members:
                db.execute_query(f"DROP VIEW IF EXISTS pg_temp.{identifier(temp_view_name(name))};")
            done.update(members)
            continue
        for name in members:
            # CREATE OR REPLACE VIEW cannot reorder existing columns in PostgreSQL.
            query = relation_query(
                name, plan, rules, schemas, {p: sorted(provider_columns(name, p)) for p in plan}, boundaries
            )
            db.execute_query(f"CREATE OR REPLACE TEMP VIEW {identifier(temp_view_name(name))} AS {query};")
            db.log.info("Source %s: %s", name, plan)
        done.update(members)
    return "pg_temp" if local_schema == "opendata" else SourceSchema(local_schema)

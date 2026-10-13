"""Import mode decisions and durable, source-level checkpoints."""

import hashlib
import json

CENSUS_OUTPUT_LAYOUT_VERSION = 2  # Per-resolution relations and 2022 category tables.
CENSUS_RESOLUTIONS = ("100m", "1km", "10km")


def resolve_mode(env_mode=None, config_mode=None):
    """An empty environment value falls back to YAML, then to legacy cleanup."""
    value = (env_mode or "").strip() or config_mode or "clean"
    parts = str(value).strip().split()
    if len(parts) == 1 and parts[0].lower() in ("clean", "update"):
        return parts[0].lower(), None
    if len(parts) == 2 and parts[0].lower() == "remove":
        return "remove", parts[1]
    raise ValueError("Import mode must be 'clean', 'update', or 'remove <source>'")


def config_hash(config, source, epsg):
    """Hash resolved source settings and the shared inputs used by its loader."""
    sources = config.get("sources", {})
    values = {"source": sources.get(source, {}), "scope": config.get("scope"), "epsg": epsg}
    if source == "zensus_2022":
        values["output_layout_version"] = CENSUS_OUTPUT_LAYOUT_VERSION
    if source != "bkg":
        values["bkg"] = sources.get("bkg", {})
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def should_run(mode, active, digest, checkpoint):
    return active and not (
        mode == "update" and checkpoint and checkpoint["status"] == "complete" and checkpoint["config_hash"] == digest
    )


def source_targets(source, config):
    """Describe loader-owned relations; never infer ownership from a shared schema."""
    cfg = config.get("sources", {}).get(source, {})
    if not cfg:
        return []
    schema = cfg.get("schema", "opendata")
    prefix = cfg.get("prefix") or ""
    targets = []

    def table(name, target_schema=schema, lowercase=True):
        targets.append({"schema": target_schema, "name": name.lower() if lowercase else name})

    def layers(names):
        for name in names or []:
            table(f"{prefix}_{name}" if prefix else name)

    if source == "bkg":
        layers(cfg.get("nuts", {}).get("layer"))
        layers(cfg.get("vg5000", {}).get("layer"))
        name = cfg.get("geogitter", {}).get("table_name")
        if name:
            table(name)
    elif source == "tabula":
        for name in ("type_elements", "layers", "materials"):
            table(f"{prefix}_{name}", lowercase=False)  # pandas quotes these identifiers.
    elif source == "plz":
        layers(["germany"])
    elif source == "openmeteo":
        table(f"{prefix}_ts_metadata")
        table("openmeteo_ts_data")  # The loader does not use prefix for this table.
    elif source == "zensus_2022":
        for dataset in cfg.get("datasets", []):
            resolutions = list(cfg.get("resolutions", []))
            if dataset["year"] == 2022:
                table(f"{prefix}_2022_{dataset['table_name']}", lowercase=False)
                # Category publication also creates views for omitted resolutions.
                resolutions = list(dict.fromkeys([*resolutions, *CENSUS_RESOLUTIONS]))
            for resolution in resolutions:
                name = f"{prefix}_{dataset['year']}_{resolution}_{dataset['table_name']}"
                table(name, lowercase=False)
                table(name + "__staging", lowercase=False)
                if dataset["year"] == 2022:
                    table(name + "_cells", lowercase=False)
    elif source == "kwp-nrw":
        for dataset in cfg.get("datasets", []):
            names = dataset.get("layer", [])
            layers(
                [
                    (f"{dataset['table_name']}_{name}" if len(names) > 1 else dataset["table_name"]).replace(
                        "_Energietraeger_OpenData", ""
                    )
                    for name in names
                ]
            )
    elif source == "opendata_bavaria":
        datasets = cfg.get("datasets", {})
        dgm = datasets.get("gelaendemodell_1m", {})
        name = dgm.get("table_name")
        if name:
            table(name)
            for factor in (4, 8, 16):
                table(f"o_{factor}_{name}")
        tn = datasets.get("tatsaechliche_nutzung", {})
        if tn:
            tn_schema = tn.get("schema", "opendata")  # Matches the TN loader default.
            name = tn.get("table_name", "tatsaechliche_nutzung")
            table(name, tn_schema)
            targets.append({"schema": tn_schema, "prefix": name.lower() + "_"})
    elif source == "lod2":
        table("building_view")
        table("building_surface")
        for name in (
            "gemeindeschluessel",
            "function",
            "rooftype",
            "grundrissaktualitaet",
            "storeys",
            "height",
            "address",
            "building_parts",
            "lod2solid_geom",
            "bld_gemeindeschluessel",
        ):
            table("helper_" + name, "building_helpers")
        # citydb is shared infrastructure, not an importer-owned output schema.
    elif source in ("osm", "dwd"):
        prefix = cfg.get("prefix") or source
        targets.append({"schema": schema, "prefix": prefix.lower() + "_"})
        if source == "osm":
            table(f"_{prefix}_scope")
            staging = cfg.get("staging_schema") or "osm"
            targets.append({"schema": staging, "all": True})
    elif source == "need":
        targets.append({"schema": cfg["schema_input"], "all": True})
    else:
        layers(cfg.get("layer"))
    for target in targets:
        target_schema = target["schema"]
        if (
            target_schema in ("infdb_import", "citydb", "citydb_pkg", "information_schema")
            or target_schema.startswith("pg_")
            or target.get("all")
            and target_schema in ("public", "opendata", "need_intern")
        ):
            raise ValueError(f"Unsafe source output schema: {target_schema}")
    return targets


def matches_target(schema, name, target):
    return schema == target["schema"] and (
        target.get("all")
        or name == target.get("name")
        or bool(target.get("prefix"))
        and name.startswith(target["prefix"])
    )


def merge_targets(previous, current):
    result = list(previous)
    for target in current:
        if target not in result:
            result.append(target)
    return result


def update_cleanup_targets(source, config, targets, load_fn):
    """Keep #154's published 2022 objects; its loader replaces data transactionally."""
    namespace = getattr(load_fn, "__globals__", {})
    publisher = namespace.get("census_tables") if isinstance(namespace, dict) else None
    if source != "zensus_2022" or not callable(getattr(publisher, "publish_category", None)):
        return targets
    cfg = config["sources"][source]
    published = source_targets(
        source,
        {
            "sources": {
                source: {**cfg, "datasets": [dataset for dataset in cfg.get("datasets", []) if dataset["year"] == 2022]}
            }
        },
    )
    # Old schema/prefix/category outputs still need cleanup; 2011 keeps its legacy path.
    return [
        target
        for target in targets
        if not any(matches_target(target["schema"], target.get("name"), current) for current in published)
    ]


def ensure_state(infdb):
    with infdb.connect() as db:
        db.execute_query("CREATE SCHEMA IF NOT EXISTS infdb_import;")
        db.execute_query("""
            CREATE TABLE IF NOT EXISTS infdb_import.source_checkpoint (
                source TEXT PRIMARY KEY,
                config_hash TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('running', 'complete', 'failed')),
                finished_at TIMESTAMPTZ,
                targets JSONB NOT NULL DEFAULT '[]'::jsonb
            );
        """)


def get_checkpoint(infdb, source):
    with infdb.connect() as db:
        rows = db.execute_query(
            """
            SELECT config_hash, status, targets
            FROM infdb_import.source_checkpoint WHERE source = %s;
        """,
            (source,),
        )
    if not rows:
        return None
    digest, status, targets = rows[0]
    return {"config_hash": digest, "status": status, "targets": targets}


def mark_started(infdb, source, digest, targets):
    # Commit before touching outputs: a killed process must remain unfinished.
    with infdb.connect() as db:
        db.execute_query(
            """
            INSERT INTO infdb_import.source_checkpoint (source, config_hash, status, targets)
            VALUES (%s, %s, 'running', %s::jsonb)
            ON CONFLICT (source) DO UPDATE SET config_hash = EXCLUDED.config_hash,
                status = 'running', finished_at = NULL, targets = EXCLUDED.targets;
        """,
            (source, digest, json.dumps(targets)),
        )


def mark_finished(infdb, source, digest, successful, targets=None):
    with infdb.connect() as db:
        db.execute_query(
            """
            UPDATE infdb_import.source_checkpoint
            SET status = %s, finished_at = CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE NULL END,
                targets = COALESCE(%s::jsonb, targets)
            WHERE source = %s AND config_hash = %s;
        """,
            (
                "complete" if successful else "failed",
                successful,
                json.dumps(targets) if targets is not None else None,
                source,
                digest,
            ),
        )


def reset_checkpoints(infdb):
    with infdb.connect() as db:
        db.execute_query("DELETE FROM infdb_import.source_checkpoint;")


def _identifier(value):
    return '"' + value.replace('"', '""') + '"'


def drop_outputs(infdb, targets, remove_source=None):
    """Drop only selected outputs. RESTRICT protects dependencies outside this source.

    Removal and checkpoint deletion share one transaction; a failed drop retains
    both the source data and its checkpoint. A retry can use the stored old targets.
    """
    with infdb.connect() as db:
        db.conn.autocommit = False
        try:
            rows = db.execute_query(
                """
                SELECT n.nspname, c.relname, c.relkind FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = ANY(%s) AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                    AND NOT c.relispartition;
            """,
                (list({target["schema"] for target in targets}),),
            )
            selected = [
                (schema, name, kind)
                for schema, name, kind in rows
                if any(matches_target(schema, name, target) for target in targets)
            ]
            # Census cell materializations depend on the compatibility views.
            for kinds, command in (("m", "MATERIALIZED VIEW"), ("v", "VIEW"), ("f", "FOREIGN TABLE"), ("rp", "TABLE")):
                names = [
                    f"{_identifier(schema)}.{_identifier(name)}" for schema, name, kind in selected if kind in kinds
                ]
                if names:
                    db.execute_query(f"DROP {command} IF EXISTS {', '.join(names)} RESTRICT;")
            if remove_source:
                db.execute_query("DELETE FROM infdb_import.source_checkpoint WHERE source = %s;", (remove_source,))
            db.conn.commit()
        except BaseException:
            db.conn.rollback()
            raise

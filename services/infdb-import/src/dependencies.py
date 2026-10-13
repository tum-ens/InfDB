"""Importer inputs in the same relation model used by downstream tools."""

from pyinfdb.dependencies import DependencyError, Input, preflight, quote_identifier, scope_patterns

# BKG executes first; only scoped consumers need its boundaries. Keys match
# sources.<key>.status, including the hyphenated keys used inside the loaders.
SCOPED_SOURCES = frozenset(
    {
        "plz",
        "basemap",
        "zensus_2022",
        "openmeteo",
        "kwp-nrw",
        "kwp-nrw-oberhausen",
        "gebaeude-neuburg",
        "waermeatlas-hessen-bensheim",
        "nrw-opencloud",
        "opendata_bavaria",
        "osm",
    }
)


def preflight_import(infdb, source):
    scoped = source in SCOPED_SOURCES
    if source == "dwd":
        scope_cfg = infdb.get_config_value([infdb.get_toolname(), "sources", "dwd", "scope"])
        scoped = True if scope_cfg is None else bool(scope_cfg)
    if source == "lod2":
        # Only the tiled branches resolve BKG geometry; Hesse uses direct URLs.
        scoped = any(
            infdb.get_config_value([infdb.get_toolname(), "sources", "lod2", region, "status"]) == "active"
            for region in ("nrw", "bavaria", "baden_wuerttemberg")
        )
    if not scoped:
        return {}
    patterns = scope_patterns(infdb.get_config_value([infdb.get_toolname(), "scope"]))
    if not patterns:
        raise DependencyError(f"{source}: scope is empty; scoped import cannot run")
    infdb.get_logger().info("Checking prerequisites for source %s", source)
    # Probe the same resolved boundary relation used by scope helpers.
    with infdb.connect() as db:
        schema = db.prepare_source_views(["bkg_vg5000_gem"], None)
        return preflight(
            infdb,
            [
                Input(
                    "scope_boundaries",
                    "opendata",
                    "bkg_vg5000_gem",
                    ("ags", "geom"),
                    scope_column="ags",
                    patterns=patterns,
                    non_null=("geom",),
                )
            ],
            db=db,
            schema_bindings={"opendata": schema},
        )


def preflight_lod2_derivation(infdb):
    return preflight(
        infdb,
        [
            Input("citydb_features", "citydb", "feature", ("id", "objectid", "objectclass_id")),
            Input("citydb_properties", "citydb", "property", ("feature_id", "name", "val_feature_id")),
            Input("citydb_geometry", "citydb", "geometry_data", ("feature_id", "geometry")),
            Input("citydb_addresses", "citydb", "address", ("id",), nonempty=False),
        ],
    )


def check_lod2_output_schema(infdb):
    """Check the independent output target before any derivation DDL."""
    schema = infdb.get_config_value([infdb.get_toolname(), "sources", "lod2", "schema"])
    quote_identifier(schema)
    with infdb.connect() as db:
        rows = db.execute_query("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
    if not rows:
        raise DependencyError(f"lod2: output schema {schema!r} missing; prepare it before derivation")


def check_lod2_outputs(infdb):
    schema = infdb.get_config_value([infdb.get_toolname(), "sources", "lod2", "schema"])
    return preflight(
        infdb,
        [
            Input("lod2_buildings", schema, "building_view", ("objectid", "geometry"), non_null=("geometry",)),
            Input(
                "lod2_surfaces", schema, "building_surface", ("building_objectid", "geometry"), non_null=("geometry",)
            ),
        ],
    )

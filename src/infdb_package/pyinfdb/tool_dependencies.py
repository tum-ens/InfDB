"""Contracts for the SQL pipelines shipped in this repository.

Complex pipelines are pinned to their actual SQL schemas until all foreign keys
and schema references can be bound together. No automatic cross-generation mix.
"""

from .dependencies import Input, preflight


def tool_inputs(infdb, ags, *, tabula_catalogue_schema=None):
    tool = infdb.get_toolname()

    def config(*keys):
        return infdb.get_config_value([tool, *keys])

    def relation(table, schema, columns=(), scope=None, **options):
        return Input(
            table, schema, table, tuple(columns), scope_column=scope, patterns=(str(ags),) if scope else (), **options
        )

    if tool == "infdb-basedata-buildings":
        schema = config("data", "input_schema")
        resolution = config("data", "census_building_type_resolution")
        inputs = [
            relation(
                "building_view",
                schema,
                ("feature_id", "objectid", "building_function_code", "geometry"),
                "gemeindeschluessel",
                non_null=("geometry",),
            ),
            relation(
                "building_surface",
                schema,
                ("building_objectid", "surface_gmlid", "surface_type", "geometry"),
                "gemeindeschluessel",
                non_null=("geometry",),
            ),
            relation("bkg_vg5000_gem", schema, ("ags", "geom"), "ags", non_null=("geom",)),
            relation(
                "grid_cells",
                schema,
                ("id", "geom", "name", "x_mp", "y_mp"),
                non_null=("geom",),
                values=(("name", "DE_Grid_ETRS89_LAEA_100m"), ("name", "DE_Grid_ETRS89_LAEA_1km")),
            ),
            relation("postcodes_germany", schema, ("geom", "plz"), non_null=("geom",)),
            relation("openmeteo_ts_metadata", schema, ("id", "name", "geom"), non_null=("geom",)),
            relation("feature", "citydb", ("id", "objectid")),
            relation("property", "citydb", ("feature_id", "name", "val_string"), nonempty=False),
            relation(
                "tabula_type_elements",
                schema,
                ("element_id", "construction_data", "element_name", "start_year", "end_year"),
                optional=True,
            ),
            relation(
                "tabula_layers",
                schema,
                ("element_id", "material_id", "material_name", "layer_index", "thickness"),
                optional=True,
            ),
            relation(
                "tabula_materials", schema, ("material_id", "thermal_conduc", "heat_capac", "density"), optional=True
            ),
        ]
        for table in dict.fromkeys(
            (
                "zensus_2022_100m_bevoelkerungszahl",
                "zensus_2022_100m_durchschn_haushaltsgroesse",
                "zensus_2022_100m_gebaeude_baujahr_mikrozensus",
                "zensus_2022_100m_gebaeude_typ_groesse",
                f"zensus_2022_{resolution}_gebaeude_typ_groesse",
            )
        ):
            inputs.append(relation(table, schema))
        for table, columns in (
            ("osm_building_polygon", ("geom", "osm_subtype", "housenumber")),
            ("osm_poi_point", ("geom", "osm_type", "osm_subtype")),
            ("osm_poi_polygon", ("geom",)),
            ("basemap_siedlungsflaeche", ("geom", "objektart", "klasse")),
            ("basemap_verkehrslinie", ("geom", "funktion_name")),
        ):
            inputs.append(relation(table, schema, columns, optional=True, non_null=("geom",)))
        for table in (
            "osm_amenity_polygon",
            "osm_landuse_polygon",
            "osm_infrastructure_polygon",
            "osm_amenity_point",
            "osm_leisure_point",
            "osm_infrastructure_point",
        ):
            columns = ("geom", "osm_type", "osm_subtype") if "infrastructure" in table else ("geom", "osm_type")
            inputs.append(relation(table, schema, columns, optional=True, non_null=("geom",)))
        inputs.append(
            relation(
                "zensus_2011_100m_gebaeude_art",
                schema,
                ("x_mp_100m", "y_mp_100m", "sonstige_gebaeude_mit_wohnraum"),
                optional=True,
            )
        )
        return inputs
    if tool == "infdb-basedata-ways":
        schema = config("data", "input_schema")
        return [
            relation(
                "basemap_verkehrslinie",
                schema,
                ("geom", "klasse", "objektart", "ogc_fid", "name", "name_kurz"),
                non_null=("geom",),
            ),
            relation("bkg_vg5000_gem", schema, ("ags", "geom"), "ags", non_null=("geom",)),
            relation("postcodes_germany", schema, ("geom", "plz"), non_null=("geom",)),
            relation(
                "buildings",
                config("data", "output_schema"),
                ("id", "street", "geom", "centroid", "assigned_way_id", "address_street_id"),
                "gemeindeschluessel",
                writable=True,
            ),
        ]
    if tool == "ro-heat":
        year = int(config("data", "input", "simulation_year"))
        inputs = [
            relation(
                "buildings",
                config("data", "input", "schema"),
                ("objectid", "floor_area", "floor_number", "building_type", "construction_year", "postcode"),
                "gemeindeschluessel",
            ),
            relation(
                "building_surface_area", "basedata", ("building_objectid", "area", "classname"), "gemeindeschluessel"
            ),
            relation("tabula_type_elements", "opendata", ("element_id", "construction_data", "element_name")),
            relation("tabula_layers", "opendata", ("element_id", "material_id", "thickness")),
            relation("tabula_materials", "opendata", ("material_id", "thermal_conduc", "heat_capac", "density")),
            relation("bld2ts", "basedata", ("bld_objectid", "ts_metadata_id")),
            # Timedata/internal SQL use basedata.buildings regardless of input.schema.
            Input(
                "weather_buildings",
                "basedata",
                "buildings",
                ("objectid",),
                scope_column="gemeindeschluessel",
                patterns=(str(ags),),
            ),
            relation(
                "openmeteo_ts_data",
                "opendata",
                ("ts_metadata_id", "time", "value"),
                non_null=("value",),
                window=("time", f"{year}-01-01", f"{year + 1}-01-01"),
            ),
        ]
        if tabula_catalogue_schema is not None:
            inputs = [
                item
                for item in inputs
                if item.logical not in {"tabula_type_elements", "tabula_layers", "tabula_materials"}
            ]
            inputs.append(
                relation(
                    "tabula_elements",
                    tabula_catalogue_schema,
                    (
                        "building_type",
                        "element_name",
                        "construction_data",
                        "start_year",
                        "end_year",
                        "material_name",
                        "layer_index",
                        "thickness",
                        "thermal_conduc",
                        "heat_capac",
                        "density",
                    ),
                )
            )
        if config("data", "input", "method") == "1R0C_internal":
            inputs.append(relation("openmeteo_ts_metadata", "opendata", ("id", "name")))
        return inputs
    if tool == "linear-heat-density":
        inputs = []
        for logical, section, scope in (
            ("building_assignment", "buildings-to-streets", "gemeindeschluessel"),
            ("streets", "streets", "ags"),
            ("heat_demand", "heat-demand", None),
        ):
            data = config("data", "input", section)
            if logical == "building_assignment":
                columns = (data["id-building-column"], data["id-ways-column"])
            else:
                columns = tuple(
                    data[key] for key in ("id-column", "geom-column") if data.get(key) not in (None, "None")
                )
                if logical == "streets":
                    columns += ("length_geo", "klasse")
                else:
                    columns += (data["heat-demand-column"],)
            inputs.append(
                Input(
                    logical,
                    data["schema"],
                    data["table"],
                    columns,
                    scope_column=scope,
                    patterns=(str(ags),) if scope else (),
                )
            )
        return inputs
    if tool == "buildings-to-street":
        inputs = []
        for logical, section in (("streets", "streets"), ("buildings", "buildings")):
            data = config("data", section)
            columns = [data["geom-column"]]
            if data.get("id-column") not in (None, "None"):
                columns.append(data["id-column"])
            inputs.append(
                Input(
                    logical,
                    data["schema"],
                    data["table"],
                    tuple(columns),
                    scope_column="gemeindeschluessel" if logical == "buildings" else None,
                    patterns=(str(ags),) if logical == "buildings" else (),
                    non_null=(data["geom-column"],),
                )
            )
        return inputs
    raise ValueError(f"No dependency contract for {tool}")


def preflight_tool(infdb, ags, format_params=None, *, db=None, schema_bindings=None, tabula_catalogue_schema=None):
    tool = infdb.get_toolname()
    bindings = preflight(
        infdb,
        tool_inputs(infdb, ags, tabula_catalogue_schema=tabula_catalogue_schema),
        bindable=tool == "buildings-to-street",
        db=db,
        schema_bindings=schema_bindings,
    )
    if tool == "buildings-to-street":
        for logical in ("streets", "buildings"):
            binding = bindings[logical]
            format_params[f"{logical}_schema"] = binding.schema
            format_params[f"{logical}_table"] = binding.table
    if tool == "infdb-basedata-buildings":
        for table in (
            "osm_poi_point",
            "osm_amenity_polygon",
            "osm_landuse_polygon",
            "osm_infrastructure_polygon",
            "osm_amenity_point",
            "osm_leisure_point",
            "osm_infrastructure_point",
            "zensus_2011_100m_gebaeude_art",
        ):
            format_params[f"mu_{table}_available"] = str(bindings[table] is not None).lower()
        for feature, tables in (
            ("osm", ("osm_building_polygon",)),
            ("poi", ("osm_poi_point", "osm_poi_polygon")),
            ("landuse", ("basemap_siedlungsflaeche",)),
            ("pedestrian", ("basemap_verkehrslinie",)),
        ):
            available = all(bindings[table] is not None for table in tables)
            format_params[f"mu_{feature}_available"] = str(available).lower()
            if not available:
                infdb.get_logger().warning("MixedUse feature skipped: %s", feature)
    return bindings

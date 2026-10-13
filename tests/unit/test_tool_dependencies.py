"""Consumer contract and provider binding tests, without external services."""

from pyinfdb.tool_dependencies import preflight_tool, tool_inputs
from test_dependencies import Facade


def buildings_facade():
    return Facade(
        "infdb-basedata-buildings",
        {
            "infdb-basedata-buildings": {
                "data": {"input_schema": "opendata", "census_building_type_resolution": "1km"}
            },
        },
    )


def populate_required(infdb, ags="05119000"):
    for item in tool_inputs(infdb, ags):
        if item.optional:
            continue
        columns = tuple(
            dict.fromkeys(
                item.columns
                + item.non_null
                + ((item.scope_column,) if item.scope_column else ())
                + tuple(column for column, _ in item.values)
            )
        ) or ("id",)
        row = tuple(ags if col == item.scope_column else "data" for col in columns)
        rows = [row]
        for column, value in item.values:
            rows.append(tuple(value if col == column else "data" for col in columns))
        infdb.db.add(item.schema, item.table, columns, rows)


def test_buildings_grid_and_weather_are_required_but_tabula_is_not():
    inputs = tool_inputs(buildings_facade(), "05119000")
    contracts = {item.logical: item for item in inputs}
    assert not contracts["grid_cells"].optional
    assert not contracts["openmeteo_ts_metadata"].optional
    assert contracts["tabula_type_elements"].optional
    assert contracts["tabula_layers"].optional
    assert contracts["tabula_materials"].optional
    assert "zensus_2022_100m_gebaeude_typ_groesse" in contracts
    assert "zensus_2022_1km_gebaeude_typ_groesse" in contracts


def test_unusable_optional_sources_disable_sql_features_and_incomplete_poi_pair():
    infdb = buildings_facade()
    populate_required(infdb)
    # Table exists but lacks the consumer's geometry column.
    infdb.db.add("opendata", "osm_building_polygon", ("wrong",), [("data",)])
    infdb.db.add("opendata", "osm_poi_point", ("geom",), [("point",)])
    params = {}
    preflight_tool(infdb, "05119000", params)
    expected_flags = {
        "mu_osm_available",
        "mu_poi_available",
        "mu_landuse_available",
        "mu_pedestrian_available",
        "mu_osm_poi_point_available",
        "mu_osm_amenity_polygon_available",
        "mu_osm_landuse_polygon_available",
        "mu_osm_infrastructure_polygon_available",
        "mu_osm_amenity_point_available",
        "mu_osm_leisure_point_available",
        "mu_osm_infrastructure_point_available",
        "mu_zensus_2011_100m_gebaeude_art_available",
    }
    assert params == dict.fromkeys(expected_flags, "false")


def test_buildings_to_street_binds_selected_foreign_schema():
    infdb = Facade(
        "buildings-to-street",
        {
            "buildings-to-street": {
                "data": {
                    "streets": {"schema": "opendata", "table": "roads", "geom-column": "geom", "id-column": "id"},
                    "buildings": {
                        "schema": "basedata",
                        "table": "buildings",
                        "geom-column": "geom",
                        "id-column": "objectid",
                    },
                }
            }
        },
    )
    infdb.db.add("opendata_fdw", "roads", ("id", "geom"), [(1, "line")], "f")
    infdb.db.add("basedata", "buildings", ("objectid", "geom", "gemeindeschluessel"), [(1, "point", "05119000")])
    params = {}
    preflight_tool(infdb, "05119000", params)
    assert str(params["streets_schema"]) == "opendata_fdw"
    assert str(params["buildings_schema"]) == "basedata"

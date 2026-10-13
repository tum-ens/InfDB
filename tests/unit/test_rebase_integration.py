"""Exercise the develop/consolidation boundaries without a live database."""

import importlib.util
import re
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from pyinfdb.dependencies import Binding, DependencyError
from pyinfdb.source_resolution import SourceSchema, format_source_sql

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools/infdb-basedata-buildings"


@pytest.mark.parametrize("optional_available", [False, True])
def test_buildings_entrypoint_formats_current_mixed_use_with_resolved_inputs(optional_available):
    spec = importlib.util.spec_from_file_location("rebased_buildings", TOOL / "main.py")
    assert spec is not None and spec.loader is not None
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    config = yaml.safe_load((TOOL / "configs/config-infdb-basedata-buildings.yml").read_text())
    infdb, db = MagicMock(), MagicMock()
    infdb.get_toolname.return_value = "infdb-basedata-buildings"
    infdb.get_env_variable.return_value = "09185149"
    infdb.get_db_parameters_dict.return_value = {"epsg": 25832}
    infdb.connect.return_value.__enter__.return_value = db

    def get_config(keys):
        value = config
        for key in keys:
            value = value.get(key) if isinstance(value, dict) else None
        return value

    infdb.get_config_value.side_effect = get_config
    db.prepare_source_views.side_effect = lambda relations, scope, schema="opendata", **kwargs: (
        "pg_temp" if schema == "opendata" else SourceSchema(schema)
    )

    def probe(connection, requirement, schema):
        assert connection is db
        if requirement.optional and not optional_available:
            raise DependencyError("optional input absent")
        return Binding(schema, requirement.table, "derived")

    rendered = []

    def execute(directory, file_list, format_params):
        for name in file_list:
            rendered.append(format_source_sql((TOOL / directory / name).read_text(), format_params))

    db.execute_sql_files.side_effect = execute
    with patch.object(pipeline, "InfDB", return_value=infdb):
        # preflight resolves its probe in the dependencies module.
        with (
            patch("pyinfdb.dependencies.probe", probe),
            patch.object(
                pipeline.os,
                "listdir",
                lambda _: sorted(path.name for path in (TOOL / "sql/buildings_sql").glob("*.sql")),
            ),
        ):
            pipeline.main()

    assert rendered
    call = db.prepare_source_views.call_args_list[0]
    requested, optional = set(call.args[0]), set(call.kwargs["optional"])
    sql = (TOOL / "sql/buildings_sql/06_z_fill_mixed_use.sql").read_text()
    sql = sql.replace("{census_building_type_resolution}", "1km")
    actual_inputs = set(re.findall(r'\{input_schema\}\."?([a-z0-9_]+)', sql))
    assert actual_inputs <= requested
    assert "zensus_2011_100m_gebaeude_art" in optional
    assert "osm_amenity_polygon" in optional
    params = db.execute_sql_files.call_args.kwargs["format_params"]
    expected = str(optional_available).lower()
    assert params["mu_zensus_2011_100m_gebaeude_art_available"] == expected
    assert params["mu_osm_amenity_polygon_available"] == expected
    assert "{mu_" not in "\n".join(rendered)


def test_mixed_buildings_receive_default_type_and_reach_heat_input():
    sql = (TOOL / "sql/buildings_sql/14_fill_building_type_postprocessing.sql").read_text()
    default_assignment = sql.split(";", 1)[0].replace("UPDATE temp_buildings b", "UPDATE temp_buildings AS b")
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE temp_buildings (building_use TEXT, building_type TEXT)")
        db.executemany(
            "INSERT INTO temp_buildings VALUES (?, ?)",
            [
                ("Residential", None),
                ("Mixed", None),
                ("Commercial", None),
                ("Mixed", "SFH"),
            ],
        )
        db.execute(default_assignment)
        assert db.execute("SELECT building_use, building_type FROM temp_buildings").fetchall() == [
            ("Residential", "AB"),
            ("Mixed", "AB"),
            ("Commercial", None),
            ("Mixed", "SFH"),
        ]
        # The heat input's actual final filter must retain the typed Mixed rows.
        heat_sql = (ROOT / "tools/ro-heat/sql/01_get_building_surface_data.sql").read_text()
        where = heat_sql[heat_sql.rindex("WHERE ") : heat_sql.rindex("ORDER BY")].format(ags="09185149")
        db.execute("ALTER TABLE temp_buildings ADD COLUMN gemeindeschluessel TEXT DEFAULT '09185149'")
        assert db.execute("SELECT count(*) FROM temp_buildings b " + where).fetchone()[0] == 3


@pytest.mark.parametrize(
    "override,match",
    [
        ({"non_residential_indicators": ["misspelled_indicator"]}, "indicator"),
        ({"non_residential_indicators": "osm_nonresidential"}, "indicator"),
        ({"max_false_positive_rate": float("nan")}, "finite"),
        ({"max_false_positive_rate": 1.1}, "between"),
        ({"share": {"min_residential_share": 0.9, "max_residential_share": 0.2}}, "shares"),
        ({"share": {"min_residential_share": 0}}, "shares"),
        ({"share": {"pedestrian_buffer_m": -1}}, "nonnegative"),
    ],
)
def test_invalid_mixed_use_configuration_fails_before_sql(override, match):
    spec = importlib.util.spec_from_file_location("mixed_config_main", TOOL / "main.py")
    assert spec is not None and spec.loader is not None
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    config = yaml.safe_load((TOOL / "configs/config-infdb-basedata-buildings.yml").read_text())
    mixed = config["infdb-basedata-buildings"]["mixed_use"]
    share = override.get("share", {})
    mixed.update({key: value for key, value in override.items() if key != "share"})
    mixed["share"].update(share)
    with pytest.raises(ValueError, match=match):
        pipeline.mixed_use_format_params(mixed)


def test_configured_exclusions_reach_sql_and_allow_empty_list():
    spec = importlib.util.spec_from_file_location("mixed_config_forwarding", TOOL / "main.py")
    assert spec is not None and spec.loader is not None
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    config = yaml.safe_load((TOOL / "configs/config-infdb-basedata-buildings.yml").read_text())
    mixed = config["infdb-basedata-buildings"]["mixed_use"]
    mixed["non_residential_indicators"] = ["osm_nonresidential"]
    assert pipeline.mixed_use_format_params(mixed)["mu_non_residential_indicators"] == "'osm_nonresidential'"
    mixed["non_residential_indicators"] = []
    assert pipeline.mixed_use_format_params(mixed)["mu_non_residential_indicators"] == ""

"""Actual tool entry points must check inputs before writing SQL."""

import sys
import types
from unittest.mock import Mock

import pytest
from dependency_helpers import ROOT, load_module, stub_src
from pyinfdb.dependencies import DependencyError
from test_dependencies import Facade
from test_tool_dependencies import populate_required


@pytest.mark.parametrize(
    "tool", ["infdb-basedata-buildings", "infdb-basedata-ways", "buildings-to-street", "linear-heat-density", "ro-heat"]
)
def test_tool_missing_inputs_fail_before_any_sql_writes(monkeypatch, tool):
    src = stub_src(
        monkeypatch,
        (
            "buildings_to_street",
            "refurbishment",
            "tabula_handling",
            "timedata",
            "heat_balance",
            "heating_season",
            "iso13790",
            "shared_walls",
            "windows",
            "entise_options",
            "tabula_data",
            "street_matching",
            "window_weather",
        ),
    )
    src.heat_balance.is_heat_balance_enabled = Mock(return_value=False) if hasattr(src, "heat_balance") else None
    src.street_matching = types.ModuleType("src.street_matching")
    src.street_matching.execute_sql_scripts = Mock()
    monkeypatch.setitem(sys.modules, "src.street_matching", src.street_matching)
    src.buildings_to_street.example_function = Mock()
    for name, attributes in (
        ("entise.core.generator", ("Generator",)),
        ("entise.io.storage", ("PostgresTimescaleStorage", "StorageConfig")),
    ):
        module = types.ModuleType(name)
        for attribute in attributes:
            setattr(module, attribute, Mock())
        monkeypatch.setitem(sys.modules, name, module)
    module = load_module(monkeypatch, "tool_main", f"tools/{tool}/main.py")
    # Real repo configuration, without invoking config/environment loaders.
    import yaml

    data = yaml.safe_load((ROOT / f"tools/{tool}/configs/config-{tool}.yml").read_text())
    infdb = Facade(tool, data)
    infdb.get_env_variable = lambda key: "05119000"
    infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
    infdb.stop_logger = Mock()
    infdb.db.get_db_engine = Mock()
    infdb.db.close = Mock()
    if tool == "ro-heat":
        # This consumer reads buildings before checking other inputs; model the missing read.
        infdb.db.get_pandas_sqlfile = Mock(side_effect=DependencyError("Unresolved dependencies: buildings"))
    infdb.db.execute_sql_files = Mock(side_effect=AssertionError("SQL ran before dependency checks"))
    infdb.db.execute_sql_file = Mock(side_effect=AssertionError("SQL ran before dependency checks"))
    monkeypatch.setattr(module, "InfDB", lambda **kwargs: infdb)
    monkeypatch.chdir(ROOT / "tools" / tool)
    with pytest.raises(DependencyError, match="Unresolved dependencies"):
        module.main()
    infdb.db.execute_sql_files.assert_not_called()
    infdb.db.execute_sql_file.assert_not_called()
    infdb.stop_logger.assert_called_once()


def test_buildings_entry_point_passes_optional_skip_flags_to_sql(monkeypatch):
    module = load_module(monkeypatch, "buildings_main", "tools/infdb-basedata-buildings/main.py")
    import yaml

    path = ROOT / "tools/infdb-basedata-buildings/configs/config-infdb-basedata-buildings.yml"
    config = yaml.safe_load(path.read_text())
    infdb = Facade("infdb-basedata-buildings", config)
    populate_required(infdb)
    infdb.get_env_variable = lambda key: "05119000"
    infdb.get_db_parameters_dict = lambda: {"epsg": 3035}
    infdb.stop_logger = Mock()
    infdb.db.execute_sql_files = Mock()
    monkeypatch.setattr(module, "InfDB", lambda **kwargs: infdb)
    monkeypatch.chdir(ROOT / "tools/infdb-basedata-buildings")
    module.main()
    params = infdb.db.execute_sql_files.call_args.kwargs["format_params"]
    assert params["mu_poi_available"] == "false"
    content = (ROOT / "tools/infdb-basedata-buildings/sql/buildings_sql/06_z_fill_mixed_use.sql").read_text()
    formatted = content.format(**params)
    assert "IF false AND to_regclass('opendata.osm_poi_point')" in formatted
    assert "IF NOT false OR to_regclass('opendata.osm_building_polygon')" in formatted


def test_buildings_to_street_executes_with_selected_provider(monkeypatch):
    src = stub_src(monkeypatch, ("buildings_to_street", "heat_balance"))
    src.heat_balance.is_heat_balance_enabled = Mock(return_value=False) if hasattr(src, "heat_balance") else None
    src.street_matching = types.ModuleType("src.street_matching")
    src.street_matching.execute_sql_scripts = Mock()
    monkeypatch.setitem(sys.modules, "src.street_matching", src.street_matching)
    src.buildings_to_street.example_function = Mock()
    module = load_module(monkeypatch, "street_main", "tools/buildings-to-street/main.py")
    import yaml

    config = yaml.safe_load((ROOT / "tools/buildings-to-street/configs/config-buildings-to-street.yml").read_text())
    infdb = Facade("buildings-to-street", config)
    data = config["buildings-to-street"]["data"]
    streets, buildings = data["streets"], data["buildings"]
    columns = tuple(dict.fromkeys((streets["geom-column"], streets["id-column"])))
    infdb.db.add("opendata_fdw", streets["table"], columns, [("data",) * len(columns)], "f")
    columns = tuple(dict.fromkeys((buildings["geom-column"], buildings["id-column"], "gemeindeschluessel")))
    row = tuple("05119000" if col == "gemeindeschluessel" else "data" for col in columns)
    infdb.db.add(buildings["schema"], buildings["table"], columns, [row])
    infdb.get_env_variable = lambda key: "05119000"
    infdb.stop_logger = Mock()
    infdb.db.execute_sql_files = Mock()
    monkeypatch.setattr(module, "InfDB", lambda **kwargs: infdb)
    module.main()
    params = infdb.db.execute_sql_files.call_args.kwargs["format_params"]
    assert str(params["streets_schema"]) == "opendata_fdw"
    sql = (ROOT / "tools/buildings-to-street/sql/01_buildings_to_street.sql").read_text().format(**params)
    assert f"FROM opendata_fdw.{streets['table']} s" in sql

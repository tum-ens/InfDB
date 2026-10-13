"""Mixed configuration and develop entrypoint contracts without a real DB."""

import copy
import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

TOOL = Path(__file__).resolve().parents[1]


@pytest.fixture
def pipeline():
    spec = importlib.util.spec_from_file_location("mixed_use_entrypoint", TOOL / "main.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("Building entrypoint loader unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def configuration():
    return yaml.safe_load((TOOL / "configs/config-infdb-basedata-buildings.yml").read_text())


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
        ({"share": {"commercial_floors_default": True}}, "finite"),
    ],
)
def test_invalid_mixed_configuration(pipeline, configuration, override, match):
    mixed = copy.deepcopy(configuration["infdb-basedata-buildings"]["mixed_use"])
    mixed.update({key: value for key, value in override.items() if key != "share"})
    mixed["share"].update(override.get("share", {}))
    with pytest.raises(ValueError, match=match):
        pipeline.mixed_use_format_params(mixed)


def test_selected_and_empty_indicator_lists(pipeline, configuration):
    mixed = configuration["infdb-basedata-buildings"]["mixed_use"]
    mixed["non_residential_indicators"] = ["osm_nonresidential", "osm_nonresidential"]
    assert pipeline.mixed_use_format_params(mixed)["mu_non_residential_indicators"] == "'osm_nonresidential'"
    mixed["non_residential_indicators"] = []
    assert pipeline.mixed_use_format_params(mixed)["mu_non_residential_indicators"] == ""


def facade(configuration):
    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-basedata-buildings"
    infdb.get_env_variable.return_value = "09185149"
    infdb.get_db_parameters_dict.return_value = {"epsg": 25832}

    def config(keys):
        value = configuration
        for key in keys:
            value = value[key]
        return value

    infdb.get_config_value.side_effect = config
    return infdb


@pytest.mark.parametrize("indicators", [["osm_nonresidential"], []])
def test_entrypoint_renders_current_develop_sql(pipeline, configuration, monkeypatch, indicators):
    configuration["infdb-basedata-buildings"]["mixed_use"]["non_residential_indicators"] = indicators
    infdb = facade(configuration)
    db = infdb.connect.return_value.__enter__.return_value
    rendered = {}

    def execute(directory, file_list, format_params):
        for name in file_list:
            rendered[name] = (TOOL / directory / name).read_text().format(**format_params)

    db.execute_sql_files.side_effect = execute
    monkeypatch.chdir(TOOL)
    with patch.object(pipeline, "InfDB", return_value=infdb):
        pipeline.main()
    assert "07_fill_occupants.sql" in rendered
    assert (
        "ARRAY['osm_nonresidential']" in rendered["06_z_fill_mixed_use.sql"]
        if indicators
        else ("ARRAY[]" in rendered["06_z_fill_mixed_use.sql"])
    )
    infdb.stop_logger.assert_called_once_with()


def test_invalid_configuration_prevents_database_work(pipeline, configuration):
    configuration["infdb-basedata-buildings"]["mixed_use"]["non_residential_indicators"] = ["not_allowlisted"]
    infdb = facade(configuration)
    with patch.object(pipeline, "InfDB", return_value=infdb), pytest.raises(ValueError, match="indicator"):
        pipeline.main()
    infdb.connect.assert_not_called()
    infdb.stop_logger.assert_called_once_with()

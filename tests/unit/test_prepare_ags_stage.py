import importlib.util
import sys
from pathlib import Path

MODULE_PATH = Path(__file__).parents[2] / "scripts" / "prepare_ags_stage.py"
SPEC = importlib.util.spec_from_file_location("prepare_ags_stage", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
_build_linear_relations = MODULE._build_linear_relations
_index_name = MODULE._index_name
_reuse_check_sql = MODULE._reuse_check_sql


def test_linear_stage_relation_inventory_is_complete():
    relations = _build_linear_relations("09185149")
    inventory = {(item.destination_schema, item.destination_relation) for item in relations}

    required = {
        ("opendata_stage", "grid_cells"),
        ("opendata_stage", "bkg_vg5000_gem"),
        ("opendata_stage", "building_view"),
        ("opendata_stage", "building_surface"),
        ("opendata_stage", "postcodes_germany"),
        ("opendata_stage", "basemap_verkehrslinie"),
        ("opendata_stage", "openmeteo_ts_metadata"),
        ("opendata_stage", "openmeteo_ts_data"),
        ("opendata_stage", "tabula_type_elements"),
        ("opendata_stage", "tabula_layers"),
        ("opendata_stage", "tabula_materials"),
        ("opendata_stage", "zensus_2022_bevoelkerungszahl"),
        ("opendata_stage", "zensus_2022_durchschn_haushaltsgroesse"),
        ("opendata_stage", "zensus_2022_gebaeude_baujahr_mikrozensus"),
        ("opendata_stage", "zensus_2022_gebaeude_typ_groesse"),
        ("citydb_stage", "feature"),
        ("citydb_stage", "property"),
        ("citydb_stage", "address"),
    }
    assert required <= inventory
    assert len(relations) == 18
    assert not any(rel.startswith(("zensus_2022_100m_", "zensus_2022_1km_")) for _, rel in inventory)


def test_building_surface_uses_requested_ags():
    relation = next(
        item for item in _build_linear_relations("09185149") if item.destination_relation == "building_surface"
    )
    assert relation.ags_column == "gemeindeschluessel"


def test_weather_stage_uses_configured_simulation_year():
    relation = next(
        item for item in _build_linear_relations("09185149", 2023) if item.destination_relation == "openmeteo_ts_data"
    )

    assert "TIMESTAMP '2023-01-01'" in relation.custom_sql
    assert "TIMESTAMP '2024-01-01'" in relation.custom_sql
    assert "TIMESTAMP '2020-01-01'" not in relation.custom_sql


def test_stage_reuse_metadata_is_scoped_to_simulation_year():
    sql = _reuse_check_sql("09185149", "snapshot-a", "linear-v3", 2023, 18)

    assert "simulation_year=2023" in sql
    assert "source_snapshot='snapshot-a'" in sql
    assert "pipeline_version='linear-v3'" in sql


def test_citydb_queries_filter_on_the_remote_server():
    relations = _build_linear_relations("09185149")
    feature = next(item for item in relations if item.destination_relation == "feature")
    property_relation = next(item for item in relations if item.destination_relation == "property")
    address = next(item for item in relations if item.destination_relation == "address")

    assert "opendata_fdw.building_view" in feature.custom_sql
    assert "opendata_fdw.building_surface" in feature.custom_sql
    assert "opendata_stage." not in feature.custom_sql
    assert "opendata_fdw.building_view" in property_relation.custom_sql
    assert "citydb_stage.feature" not in property_relation.custom_sql
    assert "p.val_address_id IS NOT NULL" in property_relation.custom_sql
    assert "p.name = 'Flaeche'" in property_relation.custom_sql
    assert "opendata_fdw.building_view" in address.custom_sql


def test_index_names_are_unique_per_index():
    relation = next(item for item in _build_linear_relations("09185149") if item.destination_relation == "grid_cells")
    index_names = [
        _index_name(relation.destination_relation, 0, index_number)
        for index_number, _ in enumerate(relation.indexes, start=1)
    ]

    assert len(index_names) == len(set(index_names))


def test_prepare_linear_benchmark_inputs_references_existing_census_module():
    source = (
        Path(__file__).parents[2] / "services" / "infdb-import" / "prepare_linear_benchmark_inputs.py"
    ).read_text()
    assert "census2022_2011" in source
    assert "census2022," not in source
    assert "census2022.load" not in source
    assert (Path(__file__).parents[2] / "services" / "infdb-import" / "src" / "census2022_2011.py").is_file()


def test_verify_destination_fdw_sources_rejects_conflicting_hostaddr_and_omitted_options(monkeypatch):
    import types

    args = types.SimpleNamespace(
        source_host="central.example.org",
        source_port=5432,
        source_database="infdb",
    )

    def _fake_run(stdout_value: str):
        def _runner(*_args, **_kwargs):
            return types.SimpleNamespace(returncode=0, stdout=stdout_value, stderr="")

        return _runner

    monkeypatch.setattr(
        MODULE.subprocess,
        "run",
        _fake_run("central_srv|host=central.example.org\x1fhostaddr=192.0.2.99\x1fport=5432\x1fdbname=infdb\n"),
    )
    import pytest

    relations = [types.SimpleNamespace(source_schema="opendata_fdw", source_relation="building_view")]

    with pytest.raises(RuntimeError, match="sets hostaddr"):
        MODULE._verify_destination_fdw_sources(["psql"], {}, args, relations)

    monkeypatch.setattr(
        MODULE.subprocess,
        "run",
        _fake_run("central_srv|host=central.example.org,other.example.org\x1fport=5432\x1fdbname=infdb\n"),
    )
    with pytest.raises(RuntimeError, match="targets host"):
        MODULE._verify_destination_fdw_sources(["psql"], {}, args, relations)

    monkeypatch.setattr(
        MODULE.subprocess,
        "run",
        _fake_run("central_srv|host=central.example.org\x1fport=5432\n"),
    )
    with pytest.raises(RuntimeError, match="targets database"):
        MODULE._verify_destination_fdw_sources(["psql"], {}, args, relations)

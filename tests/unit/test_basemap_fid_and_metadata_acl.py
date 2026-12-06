"""Regression tests for basemap_verkehrslinie FID handling and restricted-role metadata refresh."""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pyinfdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
IMPORTER_SRC = REPO_ROOT / "services" / "infdb-import" / "src"
WAYS_DIR = REPO_ROOT / "tools" / "infdb-basedata-ways"
BUILDINGS_DIR = REPO_ROOT / "tools" / "infdb-basedata-buildings"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_import_utils():
    package = ModuleType("basemap_fid_import_fixture")
    package.__path__ = [str(IMPORTER_SRC)]
    dependencies = {
        "basemap_fid_import_fixture": package,
        "chardet": ModuleType("chardet"),
        "geopandas": SimpleNamespace(GeoDataFrame=object),
        "psycopg2": ModuleType("psycopg2"),
        "requests": ModuleType("requests"),
        "bs4": SimpleNamespace(BeautifulSoup=object),
        "pySmartDL": SimpleNamespace(SmartDL=object),
        "pyinfdb": pyinfdb,
    }
    with patch.dict(sys.modules, dependencies):
        spec = importlib.util.spec_from_file_location(f"{package.__name__}.utils", IMPORTER_SRC / "utils.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module


def test_import_layers_enforces_ogc_fid_only_when_requested_and_basemap_requests_it(tmp_path: Path) -> None:
    """Default import_layers preserves source FIDs (e.g. bkg_vg5000_gem.id); basemap requests ogc_fid + -unsetFid."""
    import_utils = _load_import_utils()
    captured: list[list[str]] = []

    class FakeInfDB:
        def get_db_parameters_dict(self):
            return {
                "host": "localhost",
                "exposed_port": 5432,
                "db": "infdb",
                "user": "infdb_user",
                "password": "pw",
                "epsg": 25832,
            }

        def get_worker_logger(self):
            return logging.getLogger("test_import_layers")

    def fake_ogr2ogr(args, infdb):
        captured.append(list(args))

    with patch.object(import_utils, "_ogr2ogr", side_effect=fake_ogr2ogr):
        # Default call (e.g. bkg) must NOT override FID column or unset source FIDs
        import_utils.import_layers(
            str(tmp_path / "bkg.gpkg"),
            ["vg5000_gem"],
            "opendata",
            FakeInfDB(),
            prefix="bkg",
            scope=False,
            overwrite=True,
        )
        # Basemap-style calls explicitly request ogc_fid + -unsetFid for overwrite and append
        import_utils.import_layers(
            str(tmp_path / "by.gpkg"),
            ["verkehrslinie_bdlm"],
            "opendata",
            FakeInfDB(),
            prefix="basemap",
            layer_names=["verkehrslinie"],
            scope=False,
            overwrite=True,
            fid_column="ogc_fid",
            unset_fid=True,
        )
        import_utils.import_layers(
            str(tmp_path / "nw.gpkg"),
            ["verkehrslinie_bdlm"],
            "opendata",
            FakeInfDB(),
            prefix="basemap",
            layer_names=["verkehrslinie"],
            scope=False,
            overwrite=False,
            fid_column="ogc_fid",
            unset_fid=True,
        )

    assert len(captured) == 3
    default_lco = [captured[0][i + 1] for i in range(len(captured[0]) - 1) if captured[0][i] == "-lco"]
    assert not any(opt.startswith("FID=") for opt in default_lco), f"Default call must not override FID: {captured[0]}"
    assert "-unsetFid" not in captured[0]

    for argv in captured[1:]:
        lco_pairs = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "-lco"]
        assert "FID=ogc_fid" in lco_pairs, f"Expected -lco FID=ogc_fid in {argv}"
        assert "-unsetFid" in argv, f"Expected -unsetFid in {argv}"
    assert "-overwrite" in captured[1]
    assert "-append" in captured[2]

    basemap_src = (IMPORTER_SRC / "basemap.py").read_text(encoding="utf-8")
    assert 'fid_column="ogc_fid"' in basemap_src
    assert "unset_fid=True" in basemap_src


def test_basedata_ways_sql_uses_resolved_fid_placeholder_and_resets_stale_street_ids() -> None:
    for rel_path in ("sql/00_a_create_temp_table.sql", "sql/01_a_building_address.sql"):
        sql = (WAYS_DIR / rel_path).read_text(encoding="utf-8")
        assert "{basemap_fid_column}" in sql, f"{rel_path} must use {{basemap_fid_column}}"
        assert "v.ogc_fid" not in sql, f"{rel_path} must not hardcode v.ogc_fid"

    addr_sql = (WAYS_DIR / "sql/01_a_building_address.sql").read_text(encoding="utf-8")
    reset_idx = addr_sql.find("SET address_street_id = NULL")
    assign_idx = addr_sql.find("SET address_street_id = w.way_id")
    assert reset_idx != -1 and assign_idx != -1 and reset_idx < assign_idx, (
        "01_a_building_address.sql must clear stale address_street_id values for {ags} before reassigning"
    )


def test_resolve_basemap_fid_column_uses_ags_provider_pg_attribute_and_fails_closed() -> None:
    ways_main = _load_module("basedata_ways_main_fid_test", WAYS_DIR / "main.py")
    resolver = ways_main._resolve_basemap_fid_column

    class FakeDB:
        def __init__(
            self,
            *,
            provider_plan: dict | None = None,
            resolved_schema: str | None = "opendata",
            columns_by_schema: dict[str, list[str] | None] | None = None,
        ) -> None:
            self._provider_plan = provider_plan
            self._resolved_schema = resolved_schema
            self._columns_by_schema = columns_by_schema or {}
            self.queries: list[tuple[str, tuple | None]] = []

        def resolve_providers(self, relation, scope, input_schemas):
            return self._provider_plan

        def resolve_relation_schemas(self, relations, input_schemas):
            if self._resolved_schema is None:
                return {}
            return {rel: self._resolved_schema for rel in relations}

        def execute_query(self, sql, params=None):
            self.queries.append((sql, params))
            assert "pg_attribute" in sql, "FID probe must query pg_attribute (supports tables, FDW, and matviews)"
            schema = params[0] if params else None
            cols = self._columns_by_schema.get(schema)
            if cols is None:
                return []
            return [(True, col) for col in cols] if cols else [(True, None)]

    # Mixed local/FDW: AGS-aware provider resolver picks opendata_fdw (fid) even though opendata (ogc_fid) is first
    db_mixed = FakeDB(
        provider_plan={"mode": "single", "decisions": [{"schema": "opendata_fdw", "covers": {"09185149"}}]},
        resolved_schema="opendata",
        columns_by_schema={"opendata": ["ogc_fid"], "opendata_fdw": ["fid"]},
    )
    assert resolver(db_mixed, ["opendata", "opendata_fdw"], "opendata", scope={"ags": ["09185149"]}) == "fid"
    assert any(params and params[0] == "opendata_fdw" for _, params in db_mixed.queries)

    # Prefers ogc_fid when both exist
    db_both = FakeDB(resolved_schema="opendata", columns_by_schema={"opendata": ["fid", "ogc_fid"]})
    assert resolver(db_both, ["opendata", "opendata_fdw"], "opendata") == "ogc_fid"

    # Distinguishes missing relation from missing FID column
    db_no_rel = FakeDB(resolved_schema="opendata", columns_by_schema={"opendata": None})
    with pytest.raises(RuntimeError, match="not found"):
        resolver(db_no_rel, ["opendata"], "opendata")

    db_no_fid = FakeDB(resolved_schema="opendata", columns_by_schema={"opendata": []})
    with pytest.raises(RuntimeError, match="neither an 'ogc_fid' nor a 'fid'"):
        resolver(db_no_fid, ["opendata"], "opendata")


def test_coverage_metadata_probe_uses_pg_catalog_and_separate_and_privileges() -> None:
    from pyinfdb import provider_resolver

    db = MagicMock()
    db.execute_query.return_value = [(False, False, False)]
    assert provider_resolver.can_write_coverage_metadata(db) is False

    sql, params = db.execute_query.call_args.args
    assert "to_regclass" not in sql, "Must not call ACL-throwing to_regclass"
    assert "to_regnamespace" not in sql, "Must not call to_regnamespace"
    assert "pg_namespace" in sql and "pg_class" in sql
    assert "'SELECT, INSERT" not in sql, "PostgreSQL comma-separated privileges are ANY-OF; must check each with AND"
    for priv in ("'SELECT'", "'INSERT'", "'UPDATE'", "'DELETE'"):
        assert priv in sql
    assert params == (provider_resolver.METADATA_SCHEMA, provider_resolver.METADATA_TABLE)


def test_try_refresh_coverage_metadata_skips_cleanly_for_restricted_role(caplog: pytest.LogCaptureFixture) -> None:
    from pyinfdb import provider_resolver

    db = MagicMock()
    db.execute_query.return_value = [(True, True, False)]  # schema_exists, table_exists, can_write=False
    log = logging.getLogger("test_metadata_acl_skip")

    with (
        caplog.at_level(logging.INFO, logger=log.name),
        patch.object(provider_resolver, "create_coverage_table") as mock_create,
        patch.object(provider_resolver, "refresh_coverage_for_schema") as mock_refresh,
    ):
        refreshed = provider_resolver.try_refresh_coverage_metadata(db, ["opendata", "opendata_fdw"], log)

    assert refreshed is False
    mock_create.assert_not_called()
    mock_refresh.assert_not_called()
    assert not any(rec.levelno >= logging.WARNING for rec in caplog.records), (
        f"Restricted role skip must not emit WARNING: {[r.getMessage() for r in caplog.records]}"
    )


def test_try_refresh_coverage_metadata_skips_ddl_when_table_already_exists() -> None:
    from pyinfdb import provider_resolver

    db = MagicMock()
    db.execute_query.return_value = [(True, True, True)]  # schema_exists, table_exists, can_write
    log = logging.getLogger("test_metadata_acl_existing_table")

    with (
        patch.object(provider_resolver, "create_coverage_table") as mock_create,
        patch.object(provider_resolver, "refresh_coverage_for_schema") as mock_refresh,
    ):
        refreshed = provider_resolver.try_refresh_coverage_metadata(db, ["opendata", "opendata_fdw"], log)

    assert refreshed is True
    mock_create.assert_not_called()
    assert mock_refresh.call_count == 2


def test_try_refresh_coverage_metadata_skips_create_schema_when_schema_exists() -> None:
    from pyinfdb import provider_resolver

    db = MagicMock()
    db.execute_query.return_value = [(True, False, True)]  # schema_exists=True, table_exists=False, can_write=True
    log = logging.getLogger("test_metadata_acl_existing_schema")

    with (
        patch.object(provider_resolver, "create_coverage_table") as mock_create,
        patch.object(provider_resolver, "refresh_coverage_for_schema") as mock_refresh,
    ):
        refreshed = provider_resolver.try_refresh_coverage_metadata(db, ["opendata"], log)

    assert refreshed is True
    mock_create.assert_called_once_with(db, create_schema=False)
    mock_refresh.assert_called_once_with("opendata", None, db)


def test_try_refresh_coverage_metadata_creates_schema_and_table_when_missing() -> None:
    from pyinfdb import provider_resolver

    db = MagicMock()
    db.execute_query.return_value = [(False, False, True)]  # schema_exists=False, table_exists=False, can_write=True
    log = logging.getLogger("test_metadata_acl_create")

    with (
        patch.object(provider_resolver, "create_coverage_table") as mock_create,
        patch.object(provider_resolver, "refresh_coverage_for_schema") as mock_refresh,
    ):
        refreshed = provider_resolver.try_refresh_coverage_metadata(db, ["opendata", "opendata_fdw"], log)

    assert refreshed is True
    mock_create.assert_called_once_with(db, create_schema=True)
    assert mock_refresh.call_count == 2
    mock_refresh.assert_any_call("opendata", None, db)
    mock_refresh.assert_any_call("opendata_fdw", None, db)


def test_buildings_and_ways_tools_use_permission_aware_coverage_refresh() -> None:
    buildings_src = (BUILDINGS_DIR / "main.py").read_text(encoding="utf-8")
    ways_src = (WAYS_DIR / "main.py").read_text(encoding="utf-8")
    assert "try_refresh_coverage_metadata" in buildings_src
    assert "try_refresh_coverage_metadata" in ways_src

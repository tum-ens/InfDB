"""Offline runtime tests: real row probes, simulated PostgreSQL catalog/FDW."""

import logging
import sqlite3

import pytest
from pyinfdb.dependencies import DependencyError, Input, preflight, quote_identifier, scope_patterns


class CatalogDB:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.relations = {}
        self.queries = []
        self.unreachable = set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def prepare_source_views(self, relations, scope, schema="opendata", **kwargs):
        # Identity transport: dependency probes still run against the real fixture catalog.
        return schema

    def add(self, schema, table, columns, rows=(), kind="r"):
        if schema not in {row[1] for row in self.conn.execute("PRAGMA database_list")}:
            self.conn.execute(f"ATTACH DATABASE ':memory:' AS {quote_identifier(schema)}")
        relation = f"{quote_identifier(schema)}.{quote_identifier(table)}"
        self.conn.execute(f"CREATE TABLE {relation} ({','.join(quote_identifier(c) for c in columns)})")
        if rows:
            self.conn.executemany(f"INSERT INTO {relation} VALUES ({','.join('?' for _ in columns)})", rows)
        self.relations[relation] = (kind, columns)

    def execute_query(self, query, params=None):
        self.queries.append((query, params))
        if "FROM pg_class" in query:
            entry = self.relations.get(params[0])
            return [(entry[0],)] if entry else []
        if "FROM pg_attribute" in query:
            return [(col,) for col in self.relations[params[0]][1]]
        for relation in self.unreachable:
            if relation in query:
                raise RuntimeError("remote unavailable")
        return self.conn.execute(query.replace("%s", "?"), params or ()).fetchall()


class Facade:
    def __init__(self, tool="test-task", config=None):
        self.tool = tool
        self.config = config or {}
        self.db = CatalogDB()
        self.log = logging.getLogger("dependencies-test")

    def get_toolname(self):
        return self.tool

    def get_config_value(self, keys):
        value = self.config
        for key in keys:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value

    def get_logger(self):
        return self.log

    def connect(self):
        return self.db


@pytest.mark.parametrize("kind", ["r", "f", "v", "m", "p"])
def test_local_foreign_and_derived_providers_satisfy_same_input(kind, caplog):
    infdb = Facade()
    infdb.db.add("opendata", "boundaries", ("ags", "geom"), [("05119000", "polygon")], kind)
    with caplog.at_level(logging.INFO):
        result = preflight(infdb, [Input("scope", "opendata", "boundaries", ("ags", "geom"))])
    assert result["scope"].schema == "opendata"
    assert result["scope"].kind == {"f": "fdw", "v": "derived", "m": "derived"}.get(kind, "local")
    assert "scope ->" in caplog.text


def test_missing_relation_fails_with_task_logical_and_provider():
    with pytest.raises(DependencyError, match="test-task: grid: opendata.grid_cells: relation missing"):
        preflight(Facade(), [Input("grid", "opendata", "grid_cells")])


@pytest.mark.parametrize("rows,reason", [([], "no usable rows"), ([("05119000", None)], "no usable rows")])
def test_empty_or_null_geometry_is_not_ready(rows, reason):
    infdb = Facade()
    infdb.db.add("opendata", "boundaries", ("ags", "geom"), rows)
    with pytest.raises(DependencyError, match=reason):
        preflight(infdb, [Input("scope", "opendata", "boundaries", non_null=("geom",))])


def test_each_scope_pattern_must_have_usable_data():
    infdb = Facade()
    infdb.db.add("opendata", "boundaries", ("ags", "geom"), [("05119000", "polygon")])
    requirement = Input(
        "scope", "opendata", "boundaries", scope_column="ags", patterns=("05%", "09%"), non_null=("geom",)
    )
    with pytest.raises(DependencyError, match="scope 09%"):
        preflight(infdb, [requirement])


def test_empty_local_scope_falls_back_to_foreign_provider():
    infdb = Facade()
    infdb.db.add("opendata", "boundaries", ("ags",), [("09",)])
    infdb.db.add("opendata_fdw", "boundaries", ("ags",), [("05",)], kind="f")
    bindings = preflight(
        infdb, [Input("scope", "opendata", "boundaries", scope_column="ags", patterns=("05%",))], bindable=True
    )
    assert bindings["scope"].sql == '"opendata_fdw"."boundaries"'


def test_local_first_default_and_configurable_priority():
    infdb = Facade()
    for schema, kind in (("opendata", "r"), ("opendata_fdw", "f")):
        infdb.db.add(schema, "weather", ("id",), [(1,)], kind)
    requirement = [Input("weather", "opendata", "weather")]
    assert preflight(infdb, requirement, bindable=True)["weather"].kind == "local"
    infdb.config = {"test-task": {"dependencies": {"providers": {"weather": ["opendata_fdw", "opendata"]}}}}
    assert preflight(infdb, requirement, bindable=True)["weather"].kind == "fdw"
    infdb.db.unreachable.add('"opendata_fdw"."weather"')
    assert preflight(infdb, requirement, bindable=True)["weather"].kind == "local"


def test_malformed_provider_lists_and_unbound_fallback_are_rejected():
    infdb = Facade(config={"test-task": {"dependencies": {"providers": {"grid": "opendata_fdw"}}}})
    with pytest.raises(ValueError, match="Invalid provider list"):
        preflight(infdb, [Input("grid", "opendata", "grid_cells")], bindable=True)
    infdb.config["test-task"]["dependencies"]["providers"]["grid"] = ["opendata_fdw"]
    with pytest.raises(DependencyError, match="pinned to opendata"):
        preflight(infdb, [Input("grid", "opendata", "grid_cells")])


def test_missing_columns_falls_back_and_reports_all_failures():
    infdb = Facade()
    infdb.db.add("opendata", "data", ("id",), [(1,)])
    with pytest.raises(DependencyError, match="columns missing: geom") as error:
        preflight(infdb, [Input("data", "opendata", "data", ("id", "geom"))], bindable=True)
    assert "opendata_fdw.data: relation missing" in str(error.value)


def test_optional_input_does_not_fail_and_reports_skipped_feature(caplog):
    infdb = Facade()
    assert preflight(infdb, [Input("poi", "opendata", "poi", optional=True)]) == {"poi": None}
    assert "Optional feature skipped" in caplog.text


def test_writable_input_rejects_foreign_and_view_providers():
    for kind in ("f", "v"):
        infdb = Facade()
        infdb.db.add("basedata", "buildings", ("id",), [(1,)], kind)
        with pytest.raises(DependencyError, match="write input requires a local table"):
            preflight(infdb, [Input("buildings", "basedata", "buildings", writable=True)])


def test_required_empty_allowed_relation_still_needs_columns():
    infdb = Facade()
    infdb.db.add("citydb", "address", ("id",))
    assert preflight(infdb, [Input("address", "citydb", "address", ("id",), nonempty=False)])["address"]
    with pytest.raises(DependencyError, match="columns missing: street"):
        preflight(infdb, [Input("address", "citydb", "address", ("street",), nonempty=False)])


def test_configured_grid_resolutions_are_checked_separately():
    infdb = Facade()
    infdb.db.add("opendata", "grid_cells", ("name",), [("100m",)])
    with pytest.raises(DependencyError, match="name=1km"):
        preflight(infdb, [Input("grid", "opendata", "grid_cells", values=(("name", "100m"), ("name", "1km")))])


def test_scope_values_are_parameters_and_identifiers_are_quoted():
    infdb = Facade()
    ags = "05' OR 1=1 --"
    infdb.db.add('odd"schema', "boundaries", ("ags",), [(ags,)])
    preflight(infdb, [Input("scope", 'odd"schema', "boundaries", scope_column="ags", patterns=(ags,))])
    query, params = infdb.db.queries[-1]
    assert ags not in query and params == (ags,)
    assert '"odd""schema"."boundaries"' in query
    assert scope_patterns(["05", "09162000", "09%", "05"]) == ("05%", "09162000%", "09%")


def test_weather_requires_usable_rows_in_requested_half_open_year():
    infdb = Facade()
    infdb.db.add("opendata", "weather", ("time", "value"), [("2025-12-31", 2), ("2027-01-01", 3), ("2026-02-01", None)])
    requirement = Input(
        "weather", "opendata", "weather", non_null=("value",), window=("time", "2026-01-01", "2027-01-01")
    )
    with pytest.raises(DependencyError, match="no usable rows"):
        preflight(infdb, [requirement])
    infdb.db.conn.execute('INSERT INTO "opendata"."weather" VALUES (?, ?)', ("2026-12-31", 4))
    assert preflight(infdb, [requirement])["weather"]

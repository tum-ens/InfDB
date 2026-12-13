"""Cross-service schema contracts: Importer <-> FDW <-> Staging <-> Tool SQLs."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_fdw_required_tables_cover_all_linear_stage_sources() -> None:
    fdw_mod = _load_module(
        "infdb_fdw_setup_contract",
        REPO_ROOT / "services" / "infdb-import" / "src" / "infdb_fdw_setup.py",
    )
    stage_mod = _load_module(
        "prepare_ags_stage_contract",
        REPO_ROOT / "scripts" / "prepare_ags_stage.py",
    )

    fdw_required: dict[str, set[str]] = {
        f"{schema}_fdw": set(tables) for schema, tables in fdw_mod.DEFAULT_REQUIRED_TABLES.items()
    }
    stage_relations = stage_mod._build_linear_relations("09185149", simulation_year=2023)
    assert len(stage_relations) > 0

    missing: list[str] = []
    for rel in stage_relations:
        allowed = fdw_required.get(rel.source_schema, set())
        if rel.source_relation not in allowed:
            missing.append(f"{rel.source_schema}.{rel.source_relation}")

    assert not missing, f"Stage relations missing from FDW DEFAULT_REQUIRED_TABLES: {missing}"


def test_ro_heat_output_schema_matches_linear_heat_density_expectations() -> None:
    ro_init = (REPO_ROOT / "tools" / "ro-heat" / "sql" / "00_initialization.sql").read_text(encoding="utf-8")
    assert "buildings_refurbished_status" in ro_init
    assert "annual_heating_demand" in ro_init
    assert "building_objectid" in ro_init
    assert "floor_area" in ro_init
    assert "floor_number" in ro_init
    assert '"heating:demand[kWh]"' in ro_init

    import yaml

    lhd_cfg = yaml.safe_load(
        (REPO_ROOT / "tools" / "linear-heat-density" / "configs" / "config-linear-heat-density.yml").read_text(
            encoding="utf-8"
        )
    )
    heat_cfg = lhd_cfg["linear-heat-density"]["data"]["input"]["heat-demand"]
    assert heat_cfg["schema"] == "ro_heat"
    assert heat_cfg["table"] == "annual_heating_demand"
    assert heat_cfg["id-column"] == "building_objectid"
    assert heat_cfg["heat-demand-column"] == "heating:demand[kWh]"


def test_changelog_and_roles_sql_contracts_stay_aligned() -> None:
    changelog_sql = (REPO_ROOT / "services" / "infdb-db" / "sql" / "changelog.sql").read_text(encoding="utf-8")
    roles_sql = (REPO_ROOT / "services" / "infdb-db" / "sql" / "roles.sql").read_text(encoding="utf-8")

    table_match = re.search(
        r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+public\.changelog\s*\((.*?)\);",
        changelog_sql,
        re.IGNORECASE | re.DOTALL,
    )
    assert table_match is not None, "Could not locate CREATE TABLE public.changelog block in changelog.sql"
    table_body = table_match.group(1)
    for col in ("id", "tool", "modified_at", "comment", "modified_by", "ags", "process_id"):
        assert re.search(rf"^\s*{col}\b", table_body, re.MULTILINE), f"Missing column {col!r} in public.changelog DDL"

    assert re.search(r"CREATE\s+OR\s+REPLACE\s+FUNCTION\s+public\.fn_begin_changelog\s*\(", changelog_sql, re.I)
    assert "infdb_changelog_owner" in roles_sql
    assert re.search(r"CREATE\s+EXTENSION\s+IF\s+NOT\s+EXISTS\s+pgrouting\s+SCHEMA\s+public", roles_sql, re.I)
    assert re.search(r"GRANT\s+EXECUTE\s+ON\s+FUNCTION\s+public\.fn_begin_changelog", roles_sql, re.I)


def _find_unqualified_sql_routines(sql_text: str) -> list[str]:
    """Return unqualified routine names from CREATE [OR REPLACE] FUNCTION/PROCEDURE statements."""
    # Strip SQL block comments, line comments, and single-quoted string literals
    cleaned = re.sub(r"/\*.*?\*/", " ", sql_text, flags=re.DOTALL)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned)
    cleaned = re.sub(r"'(?:''|[^'])*'", "''", cleaned)
    ident = r'(?:"(?:""|[^"])*"|\{[A-Za-z_][A-Za-z0-9_]*\}|[A-Za-z_][A-Za-z0-9_$]*)'
    create_routine_re = re.compile(
        rf"\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)\s+"
        rf"(?P<first>{ident})(?:\s*\.\s*(?P<second>{ident}))?\s*\(",
        re.IGNORECASE,
    )
    return [m.group("first") for m in create_routine_re.finditer(cleaned) if m.group("second") is None]


def test_tool_sql_functions_and_procedures_are_schema_qualified() -> None:
    """Prevent unqualified CREATE FUNCTION/PROCEDURE in tool SQL (3DCityDB sets search_path=citydb,public)."""
    assert _find_unqualified_sql_routines("SELECT 'CREATE FUNCTION ignored()';") == []
    assert _find_unqualified_sql_routines("CREATE FUNCTION public . ok_fn() RETURNS void AS $$ $$;") == []
    assert _find_unqualified_sql_routines('CREATE FUNCTION "f.g"() RETURNS void AS $$ $$;') == ['"f.g"']

    submodule_dir = REPO_ROOT / "tools" / "pylovo-generation" / "src" / "pylovo"
    violations: list[str] = []
    for sql_file in sorted((REPO_ROOT / "tools").rglob("*.sql")):
        if submodule_dir in sql_file.parents:
            continue
        raw = sql_file.read_text(encoding="utf-8")
        for routine_name in _find_unqualified_sql_routines(raw):
            rel = sql_file.relative_to(REPO_ROOT)
            violations.append(f"{rel}: {routine_name}")
    assert not violations, (
        "Unqualified CREATE FUNCTION/PROCEDURE in tool SQL fails under restricted roles "
        f"(search_path starts with citydb): {violations}"
    )

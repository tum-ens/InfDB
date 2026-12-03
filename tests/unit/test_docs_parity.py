"""Documentation parity checks ensuring documented scripts, env vars, and SQL artifacts exist."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_documented_scripts_and_commands_exist() -> None:
    doc_files = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "docs" / "mkdocs" / "docs" / "usage" / "services" / "infdb-db.md",
        REPO_ROOT / "docs" / "mkdocs" / "docs" / "tools" / "synthetic-building-import.md",
    ]
    combined = "\n".join(p.read_text(encoding="utf-8") for p in doc_files)

    expected_paths = [
        "infdb.sh",
        "tools/tools.sh",
        "tools/tools.py",
        "configs/config-infdb-import.yml.template",
        "services/infdb-db/030_init-roles.sh",
    ]
    for rel in expected_paths:
        assert (REPO_ROOT / rel).is_file(), f"Documented repo file missing: {rel}"

    assert "infdb.sh start" in combined
    assert "infdb.sh import" in combined
    assert "030_init-roles.sh" in combined


def test_documented_env_vars_exist_in_env_template_or_compose() -> None:
    env_template = (REPO_ROOT / ".env.template").read_text(encoding="utf-8")
    db_compose = (REPO_ROOT / "services" / "infdb-db" / "compose.yml").read_text(encoding="utf-8")
    synth_doc = (REPO_ROOT / "docs" / "mkdocs" / "docs" / "tools" / "synthetic-building-import.md").read_text(
        encoding="utf-8"
    )

    for var in (
        "SERVICES_POSTGRES_ROLES_ENABLED",
        "SERVICES_POSTGRES_FDW_USER",
        "SERVICES_POSTGRES_TOOL_USER",
    ):
        assert re.search(rf"\b{var}\b", env_template), f"{var} missing from .env.template"
        assert re.search(rf"\b{var}\b", db_compose), f"{var} missing from services/infdb-db/compose.yml"

    for var in (
        "SYNTHETIC_ZENODO_RECORD_ID",
        "SYNTHETIC_ZENODO_FILENAME",
        "SYNTHETIC_DB_SCHEMA",
        "BUILDINGS_CONSTRUCTION_YEAR_SOURCE",
    ):
        assert re.search(rf"\b{var}\b", synth_doc), f"{var} missing from synthetic-building-import.md"
        assert re.search(rf"\b{var}\b", env_template), f"{var} missing from .env.template"


def test_infdb_db_doc_restore_commands_reference_real_changelog_objects() -> None:
    db_doc = (REPO_ROOT / "docs" / "mkdocs" / "docs" / "usage" / "services" / "infdb-db.md").read_text(encoding="utf-8")
    changelog_sql = (REPO_ROOT / "services" / "infdb-db" / "sql" / "changelog.sql").read_text(encoding="utf-8")
    assert "changelog_id_seq" in db_doc
    assert "BIGSERIAL PRIMARY KEY" in changelog_sql
    assert "030_init-roles.sh" in db_doc
    assert (REPO_ROOT / "services" / "infdb-db" / "030_init-roles.sh").is_file()
    assert "pg_restore" in db_doc

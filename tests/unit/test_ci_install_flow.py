"""Unit tests for CI import configuration helper, shared external volume, and infdb.sh flow."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_HELPER_PATH = REPO_ROOT / "tests" / "ci" / "configure_ci_import.py"


def _load_helper():
    spec = importlib.util.spec_from_file_location("configure_ci_import", CONFIG_HELPER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_template(tmp_path: Path) -> Path:
    configs_dir = tmp_path / "configs"
    configs_dir.mkdir()
    template = REPO_ROOT / "configs" / "config-infdb-import.yml.template"
    dest = configs_dir / "config-infdb-import.yml.template"
    dest.write_text(template.read_text(encoding="utf-8"), encoding="utf-8")
    return configs_dir


def test_configure_import_config_selects_sources_and_openmeteo(tmp_path: Path) -> None:
    helper = _load_helper()
    configs_dir = _copy_template(tmp_path)

    out_path = helper.configure_import_config(
        configs_dir,
        "09185149",
        ["bkg", "tabula", "openmeteo"],
        openmeteo_start="2024-01-01",
        openmeteo_end="2024-01-02",
        openmeteo_vars=["temperature_2m"],
    )
    data = yaml.safe_load(out_path.read_text(encoding="utf-8"))
    imp = data["infdb-import"]
    assert imp["scope"] == ["09185149"]
    assert imp["multiproccesing"]["status"] == "not-active"
    assert imp["sources"]["bkg"]["status"] == "active"
    assert imp["sources"]["tabula"]["status"] == "active"
    assert imp["sources"]["openmeteo"]["status"] == "active"
    assert imp["sources"]["dwd"]["status"] == "not-active"
    assert imp["sources"]["osm"]["status"] == "not-active"
    assert imp["sources"]["openmeteo"]["timing"]["start_time"] == "2024-01-01"
    assert imp["sources"]["openmeteo"]["timing"]["end_time"] == "2024-01-02"
    assert imp["sources"]["openmeteo"]["data"] == ["temperature_2m"]


def test_configure_import_config_validates_inputs(tmp_path: Path) -> None:
    helper = _load_helper()
    configs_dir = _copy_template(tmp_path)

    with pytest.raises(ValueError, match="scope"):
        helper.configure_import_config(configs_dir, "   ", ["bkg"])
    with pytest.raises(ValueError, match="at least one"):
        helper.configure_import_config(configs_dir, "09185149", ["  "])
    with pytest.raises(ValueError, match="Unknown import source"):
        helper.configure_import_config(configs_dir, "09185149", ["bkg", "nonexistent_source"])


def test_configure_importer_uv_cache_updates_compose_idempotently(tmp_path: Path) -> None:
    helper = _load_helper()
    compose_path = tmp_path / "compose.yml"
    src_compose = (REPO_ROOT / "services" / "infdb-import" / "compose.yml").read_text(encoding="utf-8")
    compose_path.write_text(src_compose, encoding="utf-8")

    helper.configure_importer_uv_cache(compose_path, "infdb-ci-42-uv-cache", "a")
    helper.configure_importer_uv_cache(compose_path, "infdb-ci-42-uv-cache", "a")
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    svc = data["services"]["infdb-import"]
    assert "UV_CACHE_DIR=/opt/infdb-ci-python/cache" in svc["environment"]
    assert "UV_PROJECT_ENVIRONMENT=/opt/infdb-ci-python/venv-a" in svc["environment"]
    assert "UV_LINK_MODE=hardlink" in svc["environment"]
    assert svc["volumes"].count("ci-uv-cache:/opt/infdb-ci-python") == 1
    assert data["volumes"]["ci-uv-cache"] == {"external": True, "name": "infdb-ci-42-uv-cache"}

    with pytest.raises(ValueError, match="infdb-ci-"):
        helper.configure_importer_uv_cache(compose_path, "prod-cache", "a")
    with pytest.raises(ValueError, match="instance_name"):
        helper.configure_importer_uv_cache(compose_path, "infdb-ci-42-uv-cache", "../bad")


def test_shared_import_volume_and_compose_contracts() -> None:
    db_compose = yaml.safe_load((REPO_ROOT / "services" / "infdb-db" / "compose.yml").read_text(encoding="utf-8"))
    imp_compose = yaml.safe_load((REPO_ROOT / "services" / "infdb-import" / "compose.yml").read_text(encoding="utf-8"))
    http_compose = yaml.safe_load(
        (REPO_ROOT / "services" / "infdb-http" / "docker-compose.yml").read_text(encoding="utf-8")
    )

    for doc in (db_compose, imp_compose, http_compose):
        vol = doc["volumes"]["infdb-import-data"]
        assert vol["external"] is True
        assert vol["name"] == "${IMPORT_DATA_VOLUME:-infdb-import-data}"

    assert db_compose["services"]["postgres"]["image"] == "${INFDB_DB_IMAGE:-infdb/db:pg18}"
    assert imp_compose["services"]["infdb-import"]["image"] == "${INFDB_IMPORT_IMAGE:-infdb/infdb-import:pg18}"
    hc_cmd = " ".join(db_compose["services"]["postgres"]["healthcheck"]["test"])
    assert "-h 127.0.0.1" in hc_cmd
    assert '"$$POSTGRES_USER"' in hc_cmd
    assert '"$$POSTGRES_DB"' in hc_cmd

    infdb_sh = (REPO_ROOT / "infdb.sh").read_text(encoding="utf-8")
    assert "ensure_import_data_volume" in infdb_sh
    assert "--exit-code-from infdb-import" in infdb_sh
    assert "docker compose pull --ignore-buildable" in infdb_sh
    assert "--pull never --no-recreate -d --wait" in infdb_sh
    assert "IMPORT_DATA_VOLUME=infdb-import-data" in (REPO_ROOT / ".env.template").read_text(encoding="utf-8")


def test_importer_checks_stack_compatibility_before_dropping_schemas() -> None:
    main_src = (REPO_ROOT / "services" / "infdb-import" / "main.py").read_text(encoding="utf-8")
    compat_pos = main_src.find("verify_server_stack(")
    drop_pos = main_src.find("DROP SCHEMA IF EXISTS tmp_bld")
    assert compat_pos != -1, "main.py must verify PostgreSQL/3DCityDB stack compatibility"
    assert drop_pos != -1 and compat_pos < drop_pos, "stack compatibility check must run before DROP SCHEMA"
    assert "DROP SCHEMA IF EXISTS opendata" not in main_src


def test_importer_redacts_password_and_propagates_loader_failures() -> None:
    import ast

    main_src = (REPO_ROOT / "services" / "infdb-import" / "main.py").read_text(encoding="utf-8")
    assert 'if k == "password"' in main_src
    assert 'f"Database parameters: {infdb.get_db_parameters_dict()}"' not in main_src

    # Verify via AST (formatting-independent) that main.py calls sys.exit(1) on failed processes
    # and bkg.load / openmeteo.fetch_timeseries / utils.create_building_tables re-raise exceptions.
    main_tree = ast.parse(main_src)
    has_sys_exit_1 = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "exit"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == 1
        for node in ast.walk(main_tree)
    )
    assert has_sys_exit_1

    for rel, fn_name in (
        ("services/infdb-import/src/bkg.py", "load"),
        ("services/infdb-import/src/openmeteo.py", "fetch_timeseries"),
        ("services/infdb-import/src/utils.py", "create_building_tables"),
    ):
        tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == fn_name)
        except_handlers = [n for n in ast.walk(fn) if isinstance(n, ast.ExceptHandler)]
        assert any(any(isinstance(s, ast.Raise) for s in h.body) for h in except_handlers), (
            f"{rel}:{fn_name} should re-raise caught errors"
        )


def test_infdb_client_redacts_password_in_logs(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    import logging
    from types import SimpleNamespace

    import psycopg2
    from pyinfdb.client import InfdbClient

    secret = "super-secret-ci-password-12345"
    fake_cfg = SimpleNamespace(
        get_db_parameters=lambda: {
            "host": "127.0.0.1",
            "exposed_port": 54328,
            "db": "infdb",
            "user": "infdb_user",
            "password": secret,
        }
    )

    def _fail_connect(**_kwargs):
        raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(psycopg2, "connect", _fail_connect)
    log = logging.getLogger("test-client-redact")
    with caplog.at_level(logging.DEBUG, logger="test-client-redact"):
        with pytest.raises(psycopg2.OperationalError):
            InfdbClient(fake_cfg, log)  # type: ignore[arg-type]
    assert secret not in caplog.text
    assert "***" in caplog.text


def test_gitlab_ci_runs_readme_install_e2e_and_blocking_gates() -> None:
    ci_cfg = yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))
    assert ci_cfg["default"]["tags"] == ["infdb-proxmox"]
    assert "readme-install-e2e" in ci_cfg
    job = ci_cfg["readme-install-e2e"]
    assert job["stage"] == "test"
    assert job.get("allow_failure", False) is False
    assert job.get("when") != "manual"
    assert any("tests/ci/readme_install_e2e.sh" in cmd for cmd in job["script"])
    assert any("--cleanup-only" in cmd for cmd in job.get("after_script", []))
    for blocking_job in ("pre-commit-hook", "lint", "type-check", "security"):
        assert ci_cfg[blocking_job].get("allow_failure", False) is False
    security_script = "\n".join(ci_cfg["security"]["script"])
    assert "pip-audit" in security_script
    assert "safety scan" not in security_script

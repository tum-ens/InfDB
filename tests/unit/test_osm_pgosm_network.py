"""Unit tests for OSM pgosm-flex sibling container network and proxy forwarding."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[2]
OSM_PATH = REPO_ROOT / "services" / "infdb-import" / "src" / "osm.py"


def _load_osm_module():
    pkg = types.ModuleType("osm_net_test_pkg")
    pkg.__path__ = [str(OSM_PATH.parent)]
    fake_utils = types.ModuleType("osm_net_test_pkg.utils")
    fake_utils.do_cmd = MagicMock(return_value=0)  # type: ignore[attr-defined]
    fake_pyinfdb = types.ModuleType("pyinfdb")
    fake_pyinfdb.InfDB = object  # type: ignore[attr-defined]
    with patch.dict(
        sys.modules,
        {
            "osm_net_test_pkg": pkg,
            "osm_net_test_pkg.utils": fake_utils,
            "pyinfdb": fake_pyinfdb,
        },
    ):
        spec = importlib.util.spec_from_file_location("osm_net_test_pkg.osm", OSM_PATH)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    return mod, fake_utils


def test_current_container_network_prefers_compose_network_over_default_bridge(monkeypatch) -> None:
    osm, _ = _load_osm_module()
    monkeypatch.delenv("INFDB_PGOSM_NETWORK", raising=False)
    completed = types.SimpleNamespace(returncode=0, stdout="bridge infdb-demo_default\n")
    with patch.object(osm.subprocess, "run", return_value=completed):
        assert osm._current_container_network() == "infdb-demo_default"

    monkeypatch.setenv("INFDB_PGOSM_NETWORK", "custom_net")
    assert osm._current_container_network() == "custom_net"


def test_run_pgosm_import_forwards_compose_network_and_proxy_env(monkeypatch) -> None:
    osm, fake_utils = _load_osm_module()
    monkeypatch.setenv("INFDB_PGOSM_NETWORK", "infdb-ci_default")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.org:3128")
    monkeypatch.setenv("NO_PROXY", "localhost,host.docker.internal")
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    infdb = MagicMock()
    infdb.get_worker_logger.return_value = MagicMock()
    infdb.get_db_parameters_dict.return_value = {
        "host": "host.docker.internal",
        "exposed_port": 5432,
        "db": "infdb",
        "user": "infdb_user",
        "password": "secret",
    }
    cfg = {
        "staging_schema": "osm",
        "ram": 4,
        "region": "europe/germany",
        "subregion": "bayern",
        "layerset": "everything",
        "srid": 25832,
    }

    with (
        patch.object(osm, "_docker_server_arch", return_value="amd64"),
        patch.object(osm, "_wait_for_internal_pg"),
    ):
        osm._run_pgosm_import(infdb, cfg)

    docker_run_calls = [
        call.args[1] for call in fake_utils.do_cmd.call_args_list if call.args[1][:2] == ["docker", "run"]
    ]
    assert len(docker_run_calls) == 1
    cmd = docker_run_calls[0]
    net_idx = cmd.index("--network")
    assert cmd[net_idx + 1] == "infdb-ci_default"
    assert "HTTPS_PROXY=http://proxy.example.org:3128" in cmd
    assert "NO_PROXY=localhost,host.docker.internal" in cmd

"""Unit tests for OSM pgosm-flex sibling container network, proxy forwarding, and Geofabrik prefetch."""

from __future__ import annotations

import hashlib
import importlib.util
import socket
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests
import urllib3.util.connection as urllib3_cn

REPO_ROOT = Path(__file__).resolve().parents[2]
OSM_PATH = REPO_ROOT / "services" / "infdb-import" / "src" / "osm.py"
SHARED_FILES_PATH = REPO_ROOT / "services" / "infdb-import" / "src" / "shared_files.py"


def _load_osm_module():
    pkg = types.ModuleType("osm_net_test_pkg")
    pkg.__path__ = [str(OSM_PATH.parent)]
    fake_utils = types.ModuleType("osm_net_test_pkg.utils")
    fake_utils.do_cmd = MagicMock(return_value=0)  # type: ignore[attr-defined]
    fake_pyinfdb = types.ModuleType("pyinfdb")
    fake_pyinfdb.InfDB = object  # type: ignore[attr-defined]

    sf_spec = importlib.util.spec_from_file_location("osm_net_test_pkg.shared_files", SHARED_FILES_PATH)
    assert sf_spec is not None and sf_spec.loader is not None
    sf_mod = importlib.util.module_from_spec(sf_spec)

    with patch.dict(
        sys.modules,
        {
            "osm_net_test_pkg": pkg,
            "osm_net_test_pkg.utils": fake_utils,
            "osm_net_test_pkg.shared_files": sf_mod,
            "pyinfdb": fake_pyinfdb,
        },
    ):
        sf_spec.loader.exec_module(sf_mod)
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


def test_geofabrik_urls_valid_and_rejects_traversal() -> None:
    osm, _ = _load_osm_module()
    rel_path, name, pbf_url, md5_url = osm._geofabrik_urls("europe/germany", "bayern")
    assert rel_path == "europe/germany/bayern"
    assert name == "bayern-latest.osm.pbf"
    assert pbf_url == "https://download.geofabrik.de/europe/germany/bayern-latest.osm.pbf"
    assert md5_url == f"{pbf_url}.md5"

    nested_rel, nested_name, nested_url, _ = osm._geofabrik_urls("/europe/germany/", "/bayern/oberbayern/")
    assert nested_rel == "europe/germany/bayern/oberbayern"
    assert nested_name == "oberbayern-latest.osm.pbf"
    assert nested_url == "https://download.geofabrik.de/europe/germany/bayern/oberbayern-latest.osm.pbf"

    region_only_rel, region_only_name, region_only_url, _ = osm._geofabrik_urls("europe/luxembourg", None)
    assert region_only_rel == "europe/luxembourg"
    assert region_only_name == "luxembourg-latest.osm.pbf"
    assert region_only_url == "https://download.geofabrik.de/europe/luxembourg-latest.osm.pbf"

    for bad_region, bad_sub in [
        ("", "bayern"),
        (None, "bayern"),
        ("../etc", "bayern"),
        ("europe//germany", "bayern"),
        ("europe/germany", "../passwd"),
        ("europe/germany", "bayern//oberbayern"),
        ("europe/germany", "bayern;rm -rf /"),
    ]:
        with pytest.raises(ValueError):
            osm._geofabrik_urls(bad_region, bad_sub)


def test_parse_md5_text_valid_and_invalid() -> None:
    osm, _ = _load_osm_module()
    digest = "0123456789ABCDEF0123456789abcdef"
    assert osm._parse_md5_text(f"{digest}  bayern-latest.osm.pbf\n") == digest.lower()
    with pytest.raises(ValueError):
        osm._parse_md5_text("not-a-valid-checksum")


def test_stream_download_writes_chunks(tmp_path: Path) -> None:
    osm, _ = _load_osm_module()
    dest = tmp_path / "chunked.osm.pbf"
    fake_resp = MagicMock()
    fake_resp.__enter__.return_value = fake_resp
    fake_resp.status_code = 200
    fake_resp.headers = {}
    fake_resp.iter_content.return_value = [b"part1-", b"", b"part2"]
    with patch.object(requests, "get", return_value=fake_resp) as mock_get:
        osm._stream_download("https://download.geofabrik.de/test.osm.pbf", dest, timeout=30)
    mock_get.assert_called_once_with(
        "https://download.geofabrik.de/test.osm.pbf",
        stream=True,
        timeout=30,
        headers=None,
        allow_redirects=False,
    )
    fake_resp.raise_for_status.assert_called_once()
    assert dest.read_bytes() == b"part1-part2"


def test_download_to_path_retries_with_ipv4_and_restores_gai_family(tmp_path: Path) -> None:
    osm, _ = _load_osm_module()
    dest = tmp_path / "extract.osm.pbf"
    log = MagicMock()
    orig_gai = urllib3_cn.allowed_gai_family
    seen_families: list[int] = []

    def fake_stream(url: str, path: Path, timeout: int) -> None:
        seen_families.append(urllib3_cn.allowed_gai_family())
        if len(seen_families) == 1:
            raise requests.exceptions.ConnectionError("Network is unreachable")
        path.write_bytes(b"osm-pbf-bytes")

    with patch.object(osm, "_stream_download", side_effect=fake_stream):
        osm._download_to_path("https://download.geofabrik.de/europe/germany/bayern-latest.osm.pbf", dest, log)

    assert dest.read_bytes() == b"osm-pbf-bytes"
    assert len(seen_families) == 2
    assert seen_families[1] == socket.AF_INET
    assert urllib3_cn.allowed_gai_family is orig_gai


def test_download_to_path_restores_gai_family_and_logs_resolved_ips_on_failure(tmp_path: Path) -> None:
    osm, _ = _load_osm_module()
    dest = tmp_path / "extract.osm.pbf"
    log = MagicMock()
    orig_gai = urllib3_cn.allowed_gai_family

    with (
        patch.object(osm, "_stream_download", side_effect=requests.exceptions.ConnectionError("boom")),
        patch.object(
            osm.socket, "getaddrinfo", return_value=[(socket.AF_INET, 1, 6, "", ("95.216.245.233", 443))]
        ) as gai_mock,
        pytest.raises(requests.exceptions.ConnectionError),
    ):
        osm._download_to_path("https://download.geofabrik.de/europe/germany/bayern-latest.osm.pbf", dest, log)

    assert urllib3_cn.allowed_gai_family is orig_gai
    gai_mock.assert_called_once_with("download.geofabrik.de", 443, type=socket.SOCK_STREAM)
    log.error.assert_called_once()
    assert ("AF_INET", "95.216.245.233") in log.error.call_args.args[2]


def test_prefetch_geofabrik_pbf_uses_get_config_path_full_key_and_handles_md5_rotation(
    tmp_path: Path, monkeypatch
) -> None:
    osm, _ = _load_osm_module()
    monkeypatch.delenv("INFDB_PGOSM_PREFETCH", raising=False)

    payload = b"synthetic-bavaria-pbf-data"
    expected_md5 = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    stale_md5 = "0" * 32

    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_path.return_value = str(tmp_path / "opendata")
    log = MagicMock()
    cfg = {"region": "europe/germany", "subregion": "bayern"}

    md5_calls = 0
    downloads: list[str] = []

    def fake_download(url: str, dest: Path, _log, timeout: int = 60) -> None:
        nonlocal md5_calls
        downloads.append(url)
        if url.endswith(".md5"):
            md5_calls += 1
            # First .md5 returns stale checksum (simulating Geofabrik rotation mid-download),
            # second .md5 returns the actual checksum of the downloaded payload.
            digest = stale_md5 if md5_calls == 1 else expected_md5
            dest.write_text(f"{digest}  bayern-latest.osm.pbf\n", encoding="utf-8")
        else:
            dest.write_bytes(payload)

    with patch.object(osm, "_download_to_path", side_effect=fake_download):
        result = osm._prefetch_geofabrik_pbf(infdb, cfg, log)
        assert result is not None
        pbf_path, container_name, digest = result
        assert container_name == "bayern-latest.osm.pbf"
        assert digest == expected_md5
        assert pbf_path == (
            tmp_path / "opendata" / "osm" / "europe" / "germany" / "bayern" / f"{expected_md5}-bayern-latest.osm.pbf"
        )
        assert pbf_path.read_bytes() == payload
        assert len(downloads) == 3  # initial .md5 + .pbf + refreshed .md5

        # Second call with identical remote MD5 must reuse cached PBF without re-downloading it.
        result2 = osm._prefetch_geofabrik_pbf(infdb, cfg, log)
        assert result2 == result
        assert len(downloads) == 4  # only .md5 refreshed, .pbf reused

    # Offline fallback: if .md5 fetch fails, MD5-verified local cache is reused.
    with patch.object(osm, "_download_to_path", side_effect=requests.exceptions.ConnectionError("offline")):
        result3 = osm._prefetch_geofabrik_pbf(infdb, cfg, log)
        assert result3 == result

    # Different region with same leaf name must NOT collide with cached extract.
    with (
        patch.object(osm, "_download_to_path", side_effect=requests.exceptions.ConnectionError("offline")),
        pytest.raises(RuntimeError, match="failed to fetch Geofabrik checksum"),
    ):
        osm._prefetch_geofabrik_pbf(infdb, {"region": "north-america/us", "subregion": "bayern"}, log)

    # Opt-out via env var.
    monkeypatch.setenv("INFDB_PGOSM_PREFETCH", "0")
    assert osm._prefetch_geofabrik_pbf(infdb, cfg, log) is None


def test_resolve_osm_cache_root_handles_missing_opendata_config_key() -> None:
    osm, _ = _load_osm_module()
    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_path.side_effect = TypeError("expected str, bytes or os.PathLike object, not NoneType")
    assert osm._resolve_osm_cache_root(infdb) == Path("/workspaces/data/opendata/osm")


def test_stage_pbf_in_container_skips_when_md5_matches_and_copies_otherwise(tmp_path: Path) -> None:
    osm, fake_utils = _load_osm_module()
    expected = hashlib.md5(b"abc", usedforsecurity=False).hexdigest()
    pbf = tmp_path / f"{expected}-bayern-latest.osm.pbf"
    pbf.write_bytes(b"abc")
    infdb = MagicMock()
    log = MagicMock()

    # Matching MD5 already inside container -> no docker cp
    with patch.object(
        osm.subprocess,
        "run",
        return_value=types.SimpleNamespace(returncode=0, stdout=f"{expected}  /app/output/bayern-latest.osm.pbf\n"),
    ):
        target = osm._stage_pbf_in_container(infdb, "infdb_pgosm", pbf, "bayern-latest.osm.pbf", expected, log)
    assert target == "/app/output/bayern-latest.osm.pbf"
    assert fake_utils.do_cmd.call_count == 0

    # Missing inside container -> copies PBF to canonical container filename
    with patch.object(osm.subprocess, "run", return_value=types.SimpleNamespace(returncode=1, stdout="")):
        target = osm._stage_pbf_in_container(infdb, "infdb_pgosm", pbf, "bayern-latest.osm.pbf", expected, log)
    assert target == "/app/output/bayern-latest.osm.pbf"
    cp_cmds = [call.args[1] for call in fake_utils.do_cmd.call_args_list]
    assert cp_cmds == [["docker", "cp", str(pbf), "infdb_pgosm:/app/output/bayern-latest.osm.pbf"]]


def test_run_pgosm_import_forwards_network_safe_proxy_keys_and_input_file(monkeypatch, tmp_path: Path) -> None:
    osm, fake_utils = _load_osm_module()
    monkeypatch.setenv("INFDB_PGOSM_NETWORK", "infdb-ci_default")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:secret@proxy.example.org:3128")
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
        "region": "/europe/germany/",
        "subregion": "/bayern/",
        "layerset": "everything",
        "srid": 25832,
    }
    pbf = tmp_path / "a-bayern-latest.osm.pbf"

    with (
        patch.object(osm, "_docker_server_arch", return_value="amd64"),
        patch.object(osm, "_wait_for_internal_pg"),
        patch.object(
            osm, "_prefetch_geofabrik_pbf", return_value=(pbf, "bayern-latest.osm.pbf", "a" * 32)
        ) as prefetch_mock,
        patch.object(osm, "_stage_pbf_in_container", return_value="/app/output/bayern-latest.osm.pbf") as stage_mock,
    ):
        osm._run_pgosm_import(infdb, cfg)

    prefetch_mock.assert_called_once()
    stage_mock.assert_called_once_with(
        infdb, "infdb_pgosm", pbf, "bayern-latest.osm.pbf", "a" * 32, infdb.get_worker_logger.return_value
    )

    docker_run_calls = [
        call.args[1] for call in fake_utils.do_cmd.call_args_list if call.args[1][:2] == ["docker", "run"]
    ]
    assert len(docker_run_calls) == 1
    run_cmd = docker_run_calls[0]
    net_idx = run_cmd.index("--network")
    assert run_cmd[net_idx + 1] == "infdb-ci_default"
    # Proxy env vars must be forwarded by key name only (no credentials in docker run argv/logs).
    assert "-e" in run_cmd
    assert "HTTPS_PROXY" in run_cmd
    assert "NO_PROXY" in run_cmd
    assert all("proxy.example.org" not in arg for arg in run_cmd)

    docker_exec_calls = [
        call.args[1] for call in fake_utils.do_cmd.call_args_list if call.args[1][:2] == ["docker", "exec"]
    ]
    assert len(docker_exec_calls) == 1
    exec_cmd = docker_exec_calls[0]
    assert "--region=europe/germany" in exec_cmd
    assert "--subregion=bayern" in exec_cmd
    assert "--input-file=/app/output/bayern-latest.osm.pbf" in exec_cmd


def test_run_pgosm_import_falls_back_to_pgosm_download_when_prefetch_fails(monkeypatch) -> None:
    osm, fake_utils = _load_osm_module()
    monkeypatch.delenv("INFDB_PGOSM_NETWORK", raising=False)
    infdb = MagicMock()
    log = MagicMock()
    infdb.get_worker_logger.return_value = log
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
        patch.object(osm, "_current_container_network", return_value=""),
        patch.object(osm, "_wait_for_internal_pg"),
        patch.object(osm, "_prefetch_geofabrik_pbf", side_effect=RuntimeError("offline")),
    ):
        osm._run_pgosm_import(infdb, cfg)

    log.warning.assert_called()
    docker_exec_calls = [
        call.args[1] for call in fake_utils.do_cmd.call_args_list if call.args[1][:2] == ["docker", "exec"]
    ]
    assert len(docker_exec_calls) == 1
    assert all(not arg.startswith("--input-file=") for arg in docker_exec_calls[0])


def test_geofabrik_base_urls_parses_default_override_and_rejects_invalid(monkeypatch):
    osm, _ = _load_osm_module()
    monkeypatch.delenv("OSM_GEOFABRIK_BASE_URL", raising=False)
    assert osm._geofabrik_base_urls() == ["https://download.geofabrik.de"]

    monkeypatch.setenv("OSM_GEOFABRIK_BASE_URL", "https://mirror.example.org/osm/, https://download.geofabrik.de/")
    assert osm._geofabrik_base_urls() == ["https://mirror.example.org/osm", "https://download.geofabrik.de"]

    monkeypatch.setenv("OSM_GEOFABRIK_BASE_URL", "ftp://invalid.example.org/osm")
    with pytest.raises(ValueError, match="invalid OSM_GEOFABRIK_BASE_URL"):
        osm._geofabrik_base_urls()


def test_prefetch_geofabrik_pbf_falls_back_to_second_base_url(tmp_path, monkeypatch):
    osm, _ = _load_osm_module()
    monkeypatch.setenv("OSM_GEOFABRIK_BASE_URL", "https://primary.example.org/osm,https://backup.example.org/osm")
    infdb = MagicMock()
    infdb.get_toolname.return_value = "infdb-import"
    infdb.get_config_path.return_value = str(tmp_path)
    cfg = {"region": "europe/germany", "subregion": "bayern"}
    log = MagicMock()

    payload = b"mirror-pbf-bytes"
    digest = hashlib.md5(payload, usedforsecurity=False).hexdigest()
    seen_urls: list[str] = []

    def fake_download(url, dest, _log, timeout=60):
        seen_urls.append(url)
        if url.startswith("https://primary.example.org"):
            raise OSError("primary unreachable")
        if url.endswith(".md5"):
            dest.write_text(f"{digest}  bayern-latest.osm.pbf\n", encoding="utf-8")
        else:
            dest.write_bytes(payload)

    with patch.object(osm, "_download_to_path", side_effect=fake_download):
        result = osm._prefetch_geofabrik_pbf(infdb, cfg, log)

    assert result is not None
    cached_pbf, pbf_name, actual_md5 = result
    assert pbf_name == "bayern-latest.osm.pbf"
    assert actual_md5 == digest
    assert cached_pbf.read_bytes() == payload
    assert seen_urls == [
        "https://primary.example.org/osm/europe/germany/bayern-latest.osm.pbf.md5",
        "https://backup.example.org/osm/europe/germany/bayern-latest.osm.pbf.md5",
        "https://backup.example.org/osm/europe/germany/bayern-latest.osm.pbf",
    ]


def test_pgosm_volume_and_container_env_overrides(monkeypatch) -> None:
    osm, _ = _load_osm_module()
    monkeypatch.delenv("OSM_PGOSM_VOLUME", raising=False)
    monkeypatch.delenv("OSM_PGOSM_CONTAINER", raising=False)
    assert osm._pgosm_volume() == "pgosm-data"
    assert osm._pgosm_container() == "infdb_pgosm"

    monkeypatch.setenv("OSM_PGOSM_VOLUME", "infdb-ci-99-weekend-pgosm-data")
    monkeypatch.setenv("OSM_PGOSM_CONTAINER", "infdb-ci-99-pgosm")
    assert osm._pgosm_volume() == "infdb-ci-99-weekend-pgosm-data"
    assert osm._pgosm_container() == "infdb-ci-99-pgosm"

    monkeypatch.setenv("OSM_PGOSM_VOLUME", "../bad/volume")
    with pytest.raises(ValueError, match="invalid OSM_PGOSM_VOLUME"):
        osm._pgosm_volume()


def test_geofabrik_urls_supports_filename_template() -> None:
    osm, _ = _load_osm_module()
    rel_path, pbf_name, pbf_url, md5_url = osm._geofabrik_urls(
        "europe/germany",
        "bayern",
        base_url="https://git.example.org/api/v4/projects/1/packages/generic/osm/latest/{filename}",
    )
    assert rel_path == "europe/germany/bayern"
    assert pbf_name == "bayern-latest.osm.pbf"
    assert pbf_url == "https://git.example.org/api/v4/projects/1/packages/generic/osm/latest/bayern-latest.osm.pbf"
    assert md5_url == "https://git.example.org/api/v4/projects/1/packages/generic/osm/latest/bayern-latest.osm.pbf.md5"


def test_download_headers_scope_job_token_to_https_auth_host_only(monkeypatch) -> None:
    osm, _ = _load_osm_module()
    monkeypatch.setenv("OSM_GEOFABRIK_JOB_TOKEN", "ephemeral-job-token")
    monkeypatch.setenv("OSM_GEOFABRIK_AUTH_HOST", "git.example.org")

    assert osm._download_headers_for_url("https://git.example.org/api/v4/file") == {"JOB-TOKEN": "ephemeral-job-token"}
    assert osm._download_headers_for_url("http://git.example.org/api/v4/file") == {}
    assert osm._download_headers_for_url("https://download.geofabrik.de/europe/germany/bayern-latest.osm.pbf") == {}
    assert osm._download_headers_for_url("https://evil.example\\@git.example.org/file") == {}
    assert osm._download_headers_for_url("https://user@git.example.org/file") == {}
    assert (
        osm._redact_url_for_log("https://user:pass@storage.example.net/file.pbf?sig=secret#frag")
        == "https://storage.example.net/file.pbf"
    )
    assert "topsecret" not in osm._redact_error_text(
        RuntimeError("Max retries exceeded with url: /signed/bayern.pbf?token=topsecret (failed)")
    )

    monkeypatch.delenv("OSM_GEOFABRIK_AUTH_HOST", raising=False)
    assert osm._download_headers_for_url("https://git.example.org/api/v4/file") == {}


def test_stream_download_strips_job_token_on_cross_host_redirect(tmp_path, monkeypatch) -> None:
    osm, _ = _load_osm_module()
    monkeypatch.setenv("OSM_GEOFABRIK_JOB_TOKEN", "ephemeral-job-token")
    monkeypatch.setenv("OSM_GEOFABRIK_AUTH_HOST", "git.example.org")

    seen_calls: list[tuple[str, dict[str, str]]] = []

    class FakeResp:
        def __init__(self, status_code: int, location: str = "", body: bytes = b"") -> None:
            self.status_code = status_code
            self.headers = {"Location": location} if location else {}
            self._body = body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def iter_content(self, chunk_size: int = 1024):
            yield self._body

    def fake_get(url, *, stream=True, timeout=60, headers=None, allow_redirects=False):
        seen_calls.append((url, dict(headers or {})))
        if url.startswith("https://git.example.org"):
            return FakeResp(302, location="https://storage.example.net/signed/bayern-latest.osm.pbf")
        return FakeResp(200, body=b"pbf-data")

    import requests

    monkeypatch.setattr(requests, "get", fake_get)
    dest = tmp_path / "bayern-latest.osm.pbf"
    osm._stream_download("https://git.example.org/api/v4/packages/bayern-latest.osm.pbf", dest, timeout=30)

    assert dest.read_bytes() == b"pbf-data"
    assert seen_calls == [
        ("https://git.example.org/api/v4/packages/bayern-latest.osm.pbf", {"JOB-TOKEN": "ephemeral-job-token"}),
        ("https://storage.example.net/signed/bayern-latest.osm.pbf", {}),
    ]

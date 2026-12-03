"""Docker Compose matrix validation across infdb.sh profiles and tools/compose.yml."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _extract_infdb_profile_paths() -> dict[str, list[str]]:
    text = (REPO_ROOT / "infdb.sh").read_text(encoding="utf-8")
    match = re.search(r"get_profile_paths\(\)\s*\{(.*?)\n\}", text, re.DOTALL)
    assert match is not None, "Could not locate get_profile_paths() in infdb.sh"
    body = match.group(1)

    profiles: dict[str, list[str]] = {}
    for case_match in re.finditer(r"^\s*([a-z0-9_-]+)\)\s*\n(.*?);;", body, re.MULTILINE | re.DOTALL):
        profile = case_match.group(1)
        block = case_match.group(2)
        paths = re.findall(r"(?:services|tools)/[A-Za-z0-9_./-]+\.ya?ml", block)
        if paths:
            profiles[profile] = paths
    return profiles


def _load_env_template() -> dict[str, str]:
    env: dict[str, str] = {}
    for raw in (REPO_ROOT / ".env.template").read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        env[key.strip()] = val.strip().strip('"').strip("'")
    return env


def test_all_infdb_sh_profile_compose_files_exist_and_parse() -> None:
    profiles = _extract_infdb_profile_paths()
    core_profiles = {"db", "import", "synthetic", "api", "admin", "notebook"}
    assert core_profiles <= set(profiles)

    for profile in sorted(core_profiles):
        for rel in profiles[profile]:
            path = REPO_ROOT / rel
            assert path.is_file(), f"Core profile {profile!r} references missing compose file {rel}"
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            assert isinstance(data, dict) and "services" in data, f"{rel} must define a 'services' mapping"


def test_tools_compose_includes_exist_and_define_linear_profile() -> None:
    tools_compose = yaml.safe_load((REPO_ROOT / "tools" / "compose.yml").read_text(encoding="utf-8"))
    includes = tools_compose.get("include", [])
    assert includes, "tools/compose.yml must include tool compose files"

    linear_services: list[str] = []
    for rel in includes:
        path = REPO_ROOT / "tools" / rel
        assert path.is_file(), f"tools/compose.yml references missing include {rel}"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for svc_name, svc_cfg in (data.get("services") or {}).items():
            if "linear" in (svc_cfg.get("profiles") or []):
                linear_services.append(svc_name)

    assert "infdb-basedata-buildings" in linear_services
    assert "ro-heat" in linear_services
    assert "linear-heat-density" in linear_services


@pytest.mark.parametrize("profile", ["db", "import", "synthetic"])
def test_docker_compose_config_renders_cleanly_with_env_template(profile: str) -> None:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not installed in this environment")
    probe = subprocess.run(["docker", "compose", "version"], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        pytest.skip("docker compose plugin not available")

    profiles = _extract_infdb_profile_paths()
    compose_path = REPO_ROOT / profiles[profile][0]
    env = {**os.environ, **_load_env_template()}
    proc = subprocess.run(
        ["docker", "compose", "-f", str(compose_path), "--profile", profile, "config", "--quiet"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"docker compose config failed for {profile}: {proc.stderr}"

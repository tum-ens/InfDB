"""Tracked files must not contain access tokens or local credential files."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# GitLab personal, project and deploy tokens; prefix followed by at least 20 token characters.
TOKEN = re.compile(rb"\b(?:glpat|gldt|glptt|glrt)-[A-Za-z0-9_-]{20,}")
LOCAL_ONLY = {"tools/sunpot/.env", "tools/sunpot/config-sunpot.yml"}
# Tracked .env files ship with the default stack credentials, so they may only point at a local database.
DB_HOST = re.compile(r"^[ \t]*(?:export[ \t]+)?\w*(?:DB|POSTGRES)_HOST[ \t]*=[ \t]*['\"]?([^'\"\s#]+)", re.MULTILINE)
# Connection URLs (e.g. DB_URL, which the metadata tool prefers over DB_HOST) are checked as well.
DB_URL = re.compile(r"postgres(?:ql)?(?:\+\w+)?://(?:[^@/\s'\"]*@)?(\[[^\]]+\]|[^:/?\s'\"]+)")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "host.docker.internal"}


def remote_db_hosts(text: str) -> list[str]:
    hosts = DB_HOST.findall(text) + DB_URL.findall(text)
    return [host for host in hosts if host not in LOCAL_HOSTS and not host.startswith("${")]


def _tracked_files() -> list[str]:
    output = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    return [name for name in output.decode("utf-8").split("\0") if name]


def test_local_credential_files_are_not_tracked() -> None:
    assert LOCAL_ONLY & set(_tracked_files()) == set()


def test_no_gitlab_token_in_tracked_files() -> None:
    found = [name for name in _tracked_files() if (ROOT / name).is_file() and TOKEN.search((ROOT / name).read_bytes())]
    assert found == []


def test_tracked_env_files_use_a_local_database() -> None:
    found: dict[str, list[str]] = {}
    for name in _tracked_files():
        basename = Path(name).name
        if (basename.startswith(".env") or basename.endswith(".env")) and (ROOT / name).is_file():
            hosts = remote_db_hosts((ROOT / name).read_text(encoding="utf-8"))
            if hosts:
                found[name] = hosts
    assert found == {}


def test_db_host_pattern() -> None:
    text = "DB_HOST = db.example.org\nexport PG_DB_HOST='localhost'\n# DB_HOST=x\nDB_HOST=${DB_HOST}\n"
    text += 'SERVICES_POSTGRES_HOST="host.docker.internal"\nDB_HOST=\nPOSTGRES_HOST=192.0.2.5\n'
    assert remote_db_hosts(text) == ["db.example.org", "192.0.2.5"]


def test_db_url_pattern() -> None:
    text = "DB_URL=postgresql://infdb_user:infdb@db.example.org/infdb\n"
    text += "A=postgresql+psycopg2://u:p@localhost:5432/x B=postgres://[::1]:5432/x C=postgresql://${DB_HOST}/x\n"
    assert remote_db_hosts(text) == ["db.example.org"]


def test_token_pattern_matches_and_ignores_redacted() -> None:
    assert TOKEN.search(b"PASSWORD=glpat-" + b"x" * 20) is not None
    assert TOKEN.search(b"PASSWORD=glpat-<REDACTED>") is None


def test_sunpot_generate_env_excludes_registry_credentials() -> None:
    spec = importlib.util.spec_from_file_location("sunpot_generate_env", ROOT / "tools/sunpot/generate-env.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with tempfile.TemporaryDirectory() as tmpdir:
        out_env = Path(tmpdir) / ".env"
        mod.file_path = str(out_env)  # type: ignore[attr-defined]
        mod.generate_env(  # type: ignore[attr-defined]
            {
                "USERNAME": "gitlab-token-user",
                "PASSWORD": "dummy-registry-password",
                "GML_DIR": "data/gml",
                "SUNSET_DIR": "data/sunset",
                "lowercase": "ignored",
            }
        )
        written = out_env.read_text(encoding="utf-8")
    assert "USERNAME=" not in written
    assert "PASSWORD=" not in written
    assert "GML_DIR=data/gml\n" in written
    assert "SUNSET_DIR=data/sunset\n" in written
    assert "lowercase=" not in written

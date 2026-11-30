"""Tracked files must not contain access tokens or local credential files."""

from __future__ import annotations

import ast
import importlib.util
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# GitLab personal, project and deploy tokens; prefix followed by at least 20 token characters.
TOKEN = re.compile(rb"\b(?:glpat|gldt|glptt|glrt)-[A-Za-z0-9_-]{20,}")
# Hardcoded WebDAV / OpenCloud access tokens in tracked configs, inline YAML, or documentation.
WEBDAV_TOKEN = re.compile(
    r"(?:^|[{,\s])#?[ \t]*(?:-[ \t]+)?"
    r"[\"']?(?:access_token|WEBDAV_NEED_INTERNAL_ACCESS_TOKEN)[\"']?[ \t]*[:=][ \t]*"
    r"(?:\"([^\"\r\n]+)\"|'([^'\r\n]+)'|([^\s#,}\]\r\n][^#,}\]\r\n]*))",
    re.MULTILINE | re.IGNORECASE,
)
WEBDAV_SAFE_PLACEHOLDERS = {
    "",
    "none",
    "null",
    "your-token",
    "your_token",
    "<token>",
    "<redacted>",
    "change-me",
    "changeme",
    "replace-with-token",
    "replace_with_token",
    "replace_me_with_token",
    "replace-me-with-token",
    "str",
    "str | none",
    "access_token",
    "token",
    "secret",
    "password",
    "***",
}
WEBDAV_PYTHON_KEYS = {"access_token", "webdav_need_internal_access_token"}
WEBDAV_PYTHON_FIXTURE_FILES = {
    "tests/unit/test_no_tracked_secrets.py",
    "tests/unit/test_redaction.py",
}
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


def _is_safe_webdav_value(raw: str) -> bool:
    cleaned = raw.strip().strip("\"'")
    lowered = cleaned.lower()
    return (
        not cleaned
        or lowered in WEBDAV_SAFE_PLACEHOLDERS
        or cleaned.startswith("${")
        or cleaned.startswith("<")
        or "os.getenv" in lowered
        or "os.environ" in lowered
        or "get_config_value" in lowered
        or lowered.startswith("optional[")
        or cleaned.endswith(")")
        or cleaned.endswith(",")
    )


def hardcoded_webdav_tokens(text: str) -> list[str]:
    found: list[str] = []
    for match in WEBDAV_TOKEN.finditer(text):
        raw = next((g for g in match.groups() if g is not None), "")
        if _is_safe_webdav_value(raw):
            continue
        found.append(match.group(0).strip())
    return found


def hardcoded_webdav_tokens_in_python(source: str) -> list[str]:
    found: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id.lower() in WEBDAV_PYTHON_KEYS:
                        if not _is_safe_webdav_value(node.value.value):
                            found.append(f"{target.id}=<literal>")
        elif isinstance(node, ast.AnnAssign):
            if (
                isinstance(node.target, ast.Name)
                and node.target.id.lower() in WEBDAV_PYTHON_KEYS
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and not _is_safe_webdav_value(node.value.value)
            ):
                found.append(f"{node.target.id}=<literal>")
        elif isinstance(node, ast.keyword):
            if (
                node.arg
                and node.arg.lower() in WEBDAV_PYTHON_KEYS
                and isinstance(node.value, ast.Constant)
                and isinstance(node.value.value, str)
                and not _is_safe_webdav_value(node.value.value)
            ):
                found.append(f"{node.arg}=<literal>")
        elif isinstance(node, ast.Dict):
            for key, val in zip(node.keys, node.values, strict=True):
                if (
                    isinstance(key, ast.Constant)
                    and isinstance(key.value, str)
                    and key.value.lower() in WEBDAV_PYTHON_KEYS
                    and isinstance(val, ast.Constant)
                    and isinstance(val.value, str)
                    and not _is_safe_webdav_value(val.value)
                ):
                    found.append(f"{key.value}:<literal>")
    return found


def test_no_gitlab_token_in_tracked_files() -> None:
    found = [name for name in _tracked_files() if (ROOT / name).is_file() and TOKEN.search((ROOT / name).read_bytes())]
    assert found == []


def test_no_hardcoded_webdav_token_in_tracked_files() -> None:
    found: dict[str, int] = {}
    for name in _tracked_files():
        path = ROOT / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if name.endswith(".py"):
            if name in WEBDAV_PYTHON_FIXTURE_FILES:
                continue
            matches = hardcoded_webdav_tokens_in_python(text)
        else:
            matches = hardcoded_webdav_tokens(text)
        if matches:
            found[name] = len(matches)
    assert found == {}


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


def test_webdav_token_pattern_matches_literals_and_allows_placeholders() -> None:
    safe = (
        "access_token: None\n"
        '# WEBDAV_NEED_INTERNAL_ACCESS_TOKEN="<token>"\n'
        "- WEBDAV_NEED_INTERNAL_ACCESS_TOKEN=${WEBDAV_NEED_INTERNAL_ACCESS_TOKEN:-}\n"
        "WEBDAV_NEED_INTERNAL_ACCESS_TOKEN=replace-with-token\n"
    )
    assert hardcoded_webdav_tokens(safe) == []
    leaked = (
        'access_token: "alpha bravo charlie delta echo foxtrot"\n'
        '# WEBDAV_NEED_INTERNAL_ACCESS_TOKEN: "hotel india juliet kilo lima mike"\n'
        '"access_token": "strawberry mango kiwi lime peach plum"\n'
        "webdav: {username: need, access_token: november oscar papa quebec romeo sierra}\n"
    )
    assert len(hardcoded_webdav_tokens(leaked)) == 4
    py_leaked = (
        'access_token = "strawberry alpha bravo charlie"\n'
        'cfg = {"WEBDAV_NEED_INTERNAL_ACCESS_TOKEN": "delta echo foxtrot"}\n'
        'download(access_token="golf hotel india")\n'
    )
    assert len(hardcoded_webdav_tokens_in_python(py_leaked)) == 3
    py_safe = 'access_token = None\ncfg = {"access_token": "<token>"}\ndownload(access_token=token_var)\n'
    assert hardcoded_webdav_tokens_in_python(py_safe) == []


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

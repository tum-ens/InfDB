"""Tool containers keep their uv venv out of the bind-mounted tool directory (#180).

``tools.py`` starts one Compose project per AGS in parallel. Every project bind-mounts
the same tool directory, so a venv inside it is shared and rebuilt concurrently.
"""

import re
import unittest
from pathlib import Path, PurePosixPath

import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"


def is_git_ignored(path):
    rel = path.relative_to(ROOT).as_posix() + "/"
    return rel in (ROOT / ".gitignore").read_text().splitlines()


def tool_compose_files():
    included = yaml.safe_load((TOOLS / "compose.yml").read_text())["include"]
    # The template is copied by create_new_tool.sh, so new tools inherit its settings.
    return [TOOLS / path for path in included] + [TOOLS / "_framework" / "compose.yml"]


def environment(service):
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env if "=" in item)
    return env


def workdir(dockerfile):
    return re.findall(r"^WORKDIR\s+(\S+)", dockerfile.read_text(), re.MULTILINE)[-1]


def runs_uv(dockerfile):
    return re.search(r'^CMD\s+\["uv"', dockerfile.read_text(), re.MULTILINE) is not None


def mounts(service):
    """Return (bind-mount targets, anonymous volume targets) of a service."""
    binds, anonymous = [], []
    for volume in service.get("volumes", []):
        parts = volume.split("#")[0].strip().split(":")
        if len(parts) == 1:
            anonymous.append(PurePosixPath(parts[0]))
        elif parts[0].startswith((".", "/", "$", "~")):
            binds.append(PurePosixPath(parts[1]))
    return binds, anonymous


def uv_services():
    for compose in tool_compose_files():
        for name, service in yaml.safe_load(compose.read_text())["services"].items():
            if "build" not in service:
                continue  # prebuilt image, no uv project
            build = service["build"]
            dockerfile = (compose.parent / build["context"] / build.get("dockerfile", "Dockerfile")).resolve()
            if dockerfile.is_file() and runs_uv(dockerfile):
                yield compose, name, service, dockerfile


class ToolVenvIsolationTest(unittest.TestCase):
    def test_the_affected_tools_are_checked(self):
        names = {name for _, name, _, _ in uv_services()}
        self.assertLessEqual(
            {
                "ro-heat",
                "linear-heat-density",
                "infdb-basedata-buildings",
                "infdb-basedata-ways",
                "buildings-to-street",
                "web-urbs",
                "choose-a-name",
            },
            names,
        )

    def test_no_tool_keeps_its_venv_in_a_bind_mount(self):
        for compose, name, service, dockerfile in uv_services():
            with self.subTest(tool=name):
                default = PurePosixPath(workdir(dockerfile)) / ".venv"
                venv = PurePosixPath(environment(service).get("UV_PROJECT_ENVIRONMENT", default))
                binds, anonymous = mounts(service)
                if venv in anonymous:
                    continue  # an anonymous volume per container masks the bind mount
                shared = [target for target in binds if venv == target or target in venv.parents]
                self.assertEqual(shared, [], f"{compose.relative_to(ROOT)}: venv {venv} lies in a bind mount")

    def test_a_venv_outside_the_mount_reuses_a_persistent_package_cache(self):
        # The container venv is rebuilt on every run. tools.sh runs `down --volumes`, which deletes named volumes,
        # so the package cache is a bind mount outside the tool directory and survives between runs.
        for compose, name, service, _ in uv_services():
            env = environment(service)
            if "UV_PROJECT_ENVIRONMENT" not in env:
                continue
            with self.subTest(tool=name):
                cache = env.get("UV_CACHE_DIR")
                self.assertIsNotNone(cache, f"{compose.relative_to(ROOT)}: UV_CACHE_DIR is not set")
                sources = {
                    parts[1]: parts[0]
                    for parts in (v.split("#")[0].strip().split(":") for v in service.get("volumes", []))
                    if len(parts) > 1 and parts[0].startswith(".")
                }
                self.assertIn(cache, sources, f"{compose.relative_to(ROOT)}: {cache} is not a bind mount")
                host = (compose.parent / sources[cache]).resolve()
                self.assertNotIn(compose.parent.resolve(), [host, *host.parents], "cache inside the tool directory")
                self.assertTrue(is_git_ignored(host), f"{host} is not git-ignored")

    def test_tool_compose_files_support_standalone_profile_parsing(self):
        web_urbs = yaml.safe_load((TOOLS / "web-urbs" / "compose.yml").read_text())["services"]["web-urbs"]
        self.assertIn("AGS", web_urbs["environment"])
        self.assertNotIn("AGS=${AGS:-}", web_urbs["environment"])
        ro_heat = yaml.safe_load((TOOLS / "ro-heat" / "compose.yml").read_text())["services"]["ro-heat"]
        self.assertIn("../../.env", ro_heat.get("env_file", []))
        for compose in tool_compose_files():
            text = compose.read_text()
            self.assertNotIn(
                "SERVICES_POSTGRES_HOST:?",
                text,
                f"{compose.relative_to(ROOT)} uses a hard :? interpolation error that breaks --profile runs",
            )


if __name__ == "__main__":
    unittest.main()

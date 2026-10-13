"""Offline CD regression tests: temporary files only outside the repository."""

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("health", ROOT / "scripts/ci/check_compose_health.py")
if SPEC is None or SPEC.loader is None:
    raise ImportError("Repository test module could not be loaded")
health = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(health)


def container(service="postgres", state="running", status="healthy"):
    return {"Service": service, "State": state, "Health": status}


class ComposeHealthTests(unittest.TestCase):
    def run_check(self, snapshots, services="postgres\npgadmin\n", clock=None):
        responses = [subprocess.CompletedProcess([], 0, services)]
        responses += [subprocess.CompletedProcess([], 0, snapshot) for snapshot in snapshots]
        with (
            patch.object(health.subprocess, "run", side_effect=responses) as run,
            patch.object(health.time, "sleep") as sleep,
            patch.object(health.time, "monotonic", side_effect=clock, return_value=0),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            health.wait_for_health(timeout=10, interval=1)
        return run, sleep

    def test_waits_for_healthy_and_accepts_running_without_probe(self):
        starting = [container(status="starting"), container("pgadmin", status="")]
        ready = [container(), container("pgadmin", status="")]
        run, sleep = self.run_check([json.dumps(starting), json.dumps(ready)])
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(run.call_args.args[0], ["docker", "compose", "ps", "--all", "--format", "json"])
        self.assertTrue(run.call_args.kwargs["check"])
        self.assertLessEqual(run.call_args.kwargs["timeout"], 10)

    def test_accepts_json_lines(self):
        self.run_check(["\n".join(json.dumps(c) for c in [container(), container("pgadmin", status="")])])

    def test_accepts_single_json_object(self):
        self.run_check([json.dumps(container())], services="postgres\n")

    def test_waits_for_missing_service_and_empty_ps(self):
        ready = json.dumps([container(), container("pgadmin", status="")])
        _, sleep = self.run_check(["", json.dumps([container()]), ready])
        self.assertEqual(sleep.call_count, 2)

    def test_unhealthy_and_stopped_containers_fail(self):
        for item in [container(status="unhealthy"), container(state="exited"), container(state="dead")]:
            with self.subTest(item=item), self.assertRaisesRegex(ValueError, "Deployment failed"):
                self.run_check([json.dumps([item])], services="postgres\n")

    def test_each_replica_must_be_ready(self):
        with self.assertRaisesRegex(ValueError, "Deployment failed"):
            self.run_check([json.dumps([container(), container(status="unhealthy")])], services="postgres\n")

    def test_missing_or_starting_services_time_out(self):
        for snapshot in ["[]", json.dumps([container(status="starting")])]:
            with self.subTest(snapshot=snapshot), self.assertRaises(TimeoutError):
                self.run_check([snapshot], services="postgres\n", clock=[0, 0, 0, 11])

    def test_invalid_json_and_no_configured_services_fail(self):
        with self.assertRaises(ValueError):
            self.run_check(["invalid"])
        with self.assertRaisesRegex(ValueError, "No services"):
            self.run_check([], services="")

    def test_docker_errors_make_cli_fail(self):
        for error in [subprocess.CalledProcessError(1, "docker"), subprocess.TimeoutExpired("docker", 1)]:
            with (
                self.subTest(error=error),
                patch.object(health.subprocess, "run", side_effect=error),
                patch("sys.argv", ["check_compose_health.py"]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(health.main(), 1)


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="infdb-cd-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "checkout"
        self.target = self.base / "deploy" / "main"
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.source.mkdir()
        self.target.mkdir(parents=True)
        for relative in ["infdb.sh", "scripts/ci/check_compose_health.py"]:
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        for relative in [
            "services/infdb-db/compose.yml",
            "services/pgadmin/compose.yml",
            "services/infdb-api/fastapi/compose.yml",
            "services/infdb-api/postgrest/compose.yml",
            "services/infdb-api/pygeoapi/compose.yml",
        ]:
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        self.env_file = self.target / ".env"
        self.env_file.write_text("COMPOSE_PROFILES=api,db,admin\nBASE_NAME=existing-main\n")
        self.log = self.base / "docker.log"
        docker = self.bin / "docker"
        docker.write_text("""#!/usr/bin/env bash
printf '%s|%s|%s\\n' "$PWD" "$COMPOSE_PROJECT_NAME" "$*" >> "$DOCKER_TEST_LOG"
case "$*" in
    'compose config --services')
        printf '%s\\n' postgres pgadmin api pgrstwatch postgrest pygeowatch pygeoapi
        ;;
    'compose ps --all --format json')
        for service in postgres pgadmin api pgrstwatch postgrest pygeowatch pygeoapi; do
            printf '{"Service":"%s","State":"running","Health":"healthy"}\\n' "$service"
        done
        ;;
esac
""")
        docker.chmod(0o755)
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "CI_PROJECT_DIR": str(self.source),
            "CI_COMMIT_BRANCH": "main",
            "CI_PIPELINE_SOURCE": "push",
            "INFDB_DEPLOY_ROOT": str(self.target.parent),
            "DOCKER_TEST_LOG": str(self.log),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def deploy(self, **variables):
        return subprocess.run(
            ["bash", str(ROOT / "scripts/ci/deploy.sh")],
            env={**self.env, **variables},
            text=True,
            capture_output=True,
            timeout=10,
        )

    def test_default_deploy_preserves_config_and_volumes_and_rebuilds(self):
        (self.target / "stale.py").write_text("old code")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        log = self.log.read_text()
        self.assertIn("compose up --pull never --build --remove-orphans -d", log)
        self.assertNotIn("compose down", log)
        self.assertIn(f"{self.target}|existing-main|", log)
        self.assertEqual(self.env_file.read_text(), "COMPOSE_PROFILES=api,db,admin\nBASE_NAME=existing-main\n")
        self.assertFalse((self.target / "stale.py").exists())
        compose = (self.target / "compose.yml").read_text()
        self.assertIn("services/infdb-db/compose.yml", compose)
        self.assertIn("services/pgadmin/compose.yml", compose)
        self.assertIn("services/infdb-api/fastapi/compose.yml", compose)

    def test_develop_uses_its_own_persistent_directory(self):
        target = self.target.parent / "develop"
        target.mkdir()
        (target / ".env").write_text("COMPOSE_PROFILES=api,db,admin\nBASE_NAME=existing-develop\n")
        result = self.deploy(CI_COMMIT_BRANCH="develop")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"{target}|existing-develop|", self.log.read_text())
        self.assertFalse((self.target / "compose.yml").exists())

    def test_existing_tool_and_api_configuration_survives_sync(self):
        local_files = {
            "configs/config-ro-heat.yml": "ro-heat:\n  local: true\n",
            "configs/config-infdb-import.yml": "sources: {}\n",
            "services/pgadmin/servers.json": '{"Servers":{"1":{"Username":"production_reader"}}}\n',
            (
                "services/infdb-api/postgrest/workspaces/pgrstwatch/config-infdb-postgrest.yml"
            ): "logging:\n  level: WARNING\n",
            "services/infdb-api/pygeoapi/workspaces/pygeowatch/config-infdb-pygeoapi.yml": "logging:\n  level: ERROR\n",
            "services/infdb-api/fastapi/env_fastapi.list": "PYTHONUNBUFFERED=0\n",
            "services/infdb-api/postgrest/env_pgrstwatch.list": "SERVICES_POSTGRES_USER=production_reader\n",
            "services/infdb-api/pygeoapi/env_pygeowatch.list": "SERVICES_POSTGRES_USER=production_reader\n",
            "services/infdb-api/pygeoapi/env_pygeoapi.list": "CONTAINER_PORT=5001\n",
        }
        for relative, content in local_files.items():
            target = self.target / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
            if not relative.startswith("configs/"):
                source = self.source / relative
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text("repository default that replaces local settings\n")
        # Configuration protection must not freeze adjacent code or templates.
        for relative in [
            "configs/config-infdb-import.yml.template",
            "services/infdb-api/postgrest/workspaces/pgrstwatch/utils.py",
        ]:
            (self.source / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.source / relative).write_text("new revision\n")
            (self.target / relative).write_text("outdated revision\n")
        stale = self.target / "services/infdb-api/postgrest/workspaces/pgrstwatch/stale.py"
        stale.write_text("old code\n")

        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative, content in local_files.items():
            with self.subTest(relative=relative):
                self.assertEqual((self.target / relative).read_text(), content, relative)
        self.assertEqual((self.target / "configs/config-infdb-import.yml.template").read_text(), "new revision\n")
        self.assertEqual(
            (self.target / "services/infdb-api/postgrest/workspaces/pgrstwatch/utils.py").read_text(), "new revision\n"
        )
        self.assertFalse(stale.exists())

    def test_configuration_paths_are_literal_rsync_excludes(self):
        relatives = []
        peers = []
        for name in ["[prod]", "*prod", "?prod", r"\prod", r"\[prod]*?"]:
            workspace = f"services/infdb-api/postgrest/workspaces/pgrstwatch{name}"
            relatives.extend(
                [
                    f"configs/config-{name}.yml",
                    f"{workspace}/config-infdb-postgrest.yml",
                    f"services/infdb-api/fastapi/env_{name}.list",
                ]
            )
            # These defaults match the unescaped pattern, but have no local copy.
            peer_name = name.replace("[prod]", "p").replace("*", "x").replace("?", "x")
            if peer_name != name:
                peers.append(f"configs/config-{peer_name}.yml")
            for base, content in [(self.source, "new workspace code\n"), (self.target, "old\n")]:
                code = base / workspace / "utils.py"
                code.parent.mkdir(parents=True, exist_ok=True)
                code.write_text(content)
            (self.target / workspace / "stale.py").write_text("obsolete code\n")
        for relative in relatives:
            for base, content in [
                (self.target, "local production settings\n"),
                (self.source, "repository defaults must not replace production settings\n"),
            ]:
                config = base / relative
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(content)
        for relative in peers:
            (self.source / relative).write_text("new repository default\n")

        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in relatives:
            with self.subTest(relative=relative):
                self.assertEqual((self.target / relative).read_text(), "local production settings\n")
        for relative in peers:
            with self.subTest(peer=relative):
                self.assertEqual((self.target / relative).read_text(), "new repository default\n")
        for relative in relatives:
            if "/workspaces/" in relative:
                workspace = (self.target / relative).parent
                self.assertEqual((workspace / "utils.py").read_text(), "new workspace code\n")
                self.assertFalse((workspace / "stale.py").exists())
            # Also protect files absent from the checkout against --delete.
            (self.source / relative).unlink()
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in relatives:
            with self.subTest(deletion=relative):
                self.assertEqual((self.target / relative).read_text(), "local production settings\n")

    def test_missing_configuration_is_seeded_once_from_checkout(self):
        relatives = [
            "configs/config-ro-heat.yml",
            "services/pgadmin/servers.json",
            "services/infdb-api/postgrest/workspaces/pgrstwatch/config-infdb-postgrest.yml",
            "services/infdb-api/pygeoapi/workspaces/pygeowatch/config-infdb-pygeoapi.yml",
            "services/infdb-api/fastapi/env_fastapi.list",
            "services/infdb-api/postgrest/env_pgrstwatch.list",
            "services/infdb-api/pygeoapi/env_pygeowatch.list",
            "services/infdb-api/pygeoapi/env_pygeoapi.list",
        ]
        for relative in relatives:
            source = self.source / relative
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("initial default\n")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in relatives:
            self.assertEqual((self.target / relative).read_text(), "initial default\n", relative)
            (self.source / relative).write_text("changed repository default\n")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        for relative in relatives:
            self.assertEqual((self.target / relative).read_text(), "initial default\n", relative)

    def test_env_file_cannot_enable_volume_removal(self):
        with self.env_file.open("a") as env:
            env.write("INFDB_REMOVE_VOLUMES=true\n")
        result = self.deploy()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("compose down", self.log.read_text())

    def test_overlapping_checkout_and_deployment_are_rejected(self):
        result = self.deploy(CI_PROJECT_DIR=str(self.target))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not overlap", result.stderr)
        self.assertFalse(self.log.exists())

    def test_volume_reset_requires_explicit_manual_pipeline(self):
        result = self.deploy(INFDB_REMOVE_VOLUMES="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.log.exists())
        result = self.deploy(INFDB_REMOVE_VOLUMES="true", CI_PIPELINE_SOURCE="web")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log.read_text().count("compose down --volumes --remove-orphans"), 1)

    def test_mr_feature_tag_schedule_and_invalid_reset_are_rejected(self):
        for values in [
            {"CI_PIPELINE_SOURCE": "merge_request_event"},
            {"CI_PIPELINE_SOURCE": "schedule"},
            {"CI_COMMIT_BRANCH": "feature"},
            {"CI_COMMIT_BRANCH": ""},
            {"INFDB_REMOVE_VOLUMES": "yes"},
        ]:
            with self.subTest(values=values):
                self.assertNotEqual(self.deploy(**values).returncode, 0)
                self.assertFalse(self.log.exists())

    def test_missing_or_wrong_configuration_fails_before_copy_or_start(self):
        self.env_file.unlink()
        self.assertNotEqual(self.deploy().returncode, 0)
        self.env_file.write_text("COMPOSE_PROFILES=core,services,api,admin\nBASE_NAME=main\n")
        self.assertNotEqual(self.deploy().returncode, 0)
        self.assertFalse((self.target / "infdb.sh").exists())
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()

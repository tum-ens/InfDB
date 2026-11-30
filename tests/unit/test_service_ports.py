"""Published ports bind to SERVICES_BIND_IP when it is set, otherwise to all interfaces (#101)."""

import configparser
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BIND_PREFIX = "${SERVICES_BIND_IP:+${SERVICES_BIND_IP}:}"


class ComposeLoader(yaml.SafeLoader):
    """Safe loader that reads Compose tags such as ``!reset`` as plain values."""


def _untagged(loader, suffix, node):
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    return loader.construct_scalar(node)


ComposeLoader.add_multi_constructor("!", _untagged)


def submodules():
    config = configparser.ConfigParser()
    config.read(ROOT / ".gitmodules")
    return [ROOT / config[section]["path"] for section in config.sections()]


def published_ports():
    """Map each service to its port mappings in the Compose files maintained in this repository."""
    excluded = submodules()
    ports = {}
    for folder in ("services", "tools"):
        for path in sorted((ROOT / folder).rglob("*.y*ml")):
            if "compose" not in path.stem or any(path.is_relative_to(sub) for sub in excluded):
                continue
            config = yaml.load(path.read_text(), Loader=ComposeLoader)  # noqa: S506  # nosec B506
            for name, service in (config.get("services") or {}).items():
                for port in service.get("ports", []):
                    ports.setdefault(name, []).append(port)
    return ports


class ServicePortsTest(unittest.TestCase):
    def test_every_published_port_has_the_optional_bind_address(self):
        ports = published_ports()
        self.assertTrue(ports)
        for service, mappings in ports.items():
            for mapping in mappings:
                with self.subTest(service=service, mapping=mapping):
                    self.assertIsInstance(mapping, str)
                    self.assertTrue(mapping.startswith(BIND_PREFIX), mapping)

    def test_existing_host_and_container_ports_are_preserved(self):
        expected = {
            "postgres": "${SERVICES_POSTGRES_EXPOSED_PORT}:5432",
            "pgadmin": "${SERVICES_PGADMIN_EXPOSED_PORT}:80",
            "jupyter": "${SERVICES_JUPYTER_EXPOSED_PORT:-8888}:8888",
            "api": "${SERVICES_API_PORT}:8000",
            "postgrest": "${SERVICES_POSTGREST_PORT}:${SERVICES_POSTGREST_PORT}",
            "pygeoapi": "${SERVICES_PYGEOAPI_PORT}:${SERVICES_PYGEOAPI_PORT}",
            "infdb-http": "8080:80",
            "citydbv4": "5435:5432",
        }
        ports = published_ports()
        for service, mapping in expected.items():
            with self.subTest(service=service):
                self.assertEqual(ports[service], [BIND_PREFIX + mapping])

    def test_env_template_keeps_the_default_of_all_interfaces(self):
        lines = (ROOT / ".env.template").read_text().splitlines()
        self.assertIn("SERVICES_BIND_IP=", lines)


@unittest.skipUnless(shutil.which("docker"), "docker CLI not available")
class ComposeInterpolationTest(unittest.TestCase):
    """Let Docker Compose resolve the mapping, so the nested interpolation is checked for real."""

    @classmethod
    def setUpClass(cls):
        probe = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode != 0:
            raise unittest.SkipTest(f"docker compose plugin not available: {probe.stderr.strip()}")

    def host_ips(self, bind_ip):
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", str(ROOT))}
        if bind_ip is not None:
            env["SERVICES_BIND_IP"] = bind_ip
        compose = ROOT / "services" / "infdb-http" / "docker-compose.yml"
        result = subprocess.run(
            ["docker", "compose", "-f", str(compose), "config", "--format", "json"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            self.fail(f"docker compose config failed (rc={result.returncode}): {result.stderr.strip()}")
        (service,) = json.loads(result.stdout)["services"].values()
        return [(port.get("host_ip"), port["published"], port["target"]) for port in service["ports"]]

    def test_unset_or_empty_binds_all_interfaces(self):
        self.assertEqual(self.host_ips(None), [(None, "8080", 80)])
        self.assertEqual(self.host_ips(""), [(None, "8080", 80)])

    def test_configured_address_is_used(self):
        self.assertEqual(self.host_ips("127.0.0.1"), [("127.0.0.1", "8080", 80)])
        self.assertEqual(self.host_ips("[::1]"), [("::1", "8080", 80)])


if __name__ == "__main__":
    unittest.main()

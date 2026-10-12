"""Check host bindings without Docker, network access or a database."""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
BIND_PREFIX = "${SERVICES_BIND_IP:-0.0.0.0}:"
MCP_PORT = "127.0.0.1:${SERVICES_MCP_EXPOSED_PORT:-6003}:8000"


def global_bind_prefix():
    # #101 introduces the global binding setting; #165 also runs independently.
    template = (ROOT / ".env.template").read_text().splitlines()
    return BIND_PREFIX if any(line.startswith("SERVICES_BIND_IP=") for line in template) else ""


def published_ports():
    ports = {}
    for path in sorted((ROOT / "services").rglob("*.y*ml")):
        if "compose" not in path.stem:
            continue
        config = yaml.safe_load(path.read_text())
        for name, service in config.get("services", {}).items():
            for port in service.get("ports", []):
                ports.setdefault(name, []).append(port)
    return ports


class ServicePortsTest(unittest.TestCase):
    def test_every_published_port_uses_its_intended_host_binding(self):
        ports = published_ports()
        self.assertTrue(ports)
        prefix = global_bind_prefix()
        for service, mappings in ports.items():
            for mapping in mappings:
                with self.subTest(service=service, mapping=mapping):
                    self.assertIsInstance(mapping, str)
                    if service == "mcp":
                        self.assertEqual(mapping, MCP_PORT)
                    else:
                        self.assertTrue(mapping.startswith(prefix), mapping)

    def test_mcp_stays_on_loopback_with_its_configurable_port(self):
        self.assertEqual(published_ports()["mcp"], [MCP_PORT])

    def test_existing_host_and_container_ports_are_preserved(self):
        expected = {
            "postgres": "${SERVICES_POSTGRES_EXPOSED_PORT}:5432",
            "pgadmin": "${SERVICES_PGADMIN_EXPOSED_PORT}:80",
            "jupyter": "${SERVICES_JUPYTER_EXPOSED_PORT:-8888}:8888",
            "api": "${SERVICES_API_PORT}:8000",
            "postgrest": "${SERVICES_POSTGREST_PORT}:${SERVICES_POSTGREST_PORT}",
            "pygeoapi": "${SERVICES_PYGEOAPI_PORT}:${SERVICES_PYGEOAPI_PORT}",
            "infdb-http": "8080:80",
        }
        ports = published_ports()
        prefix = global_bind_prefix()
        for service, mapping in expected.items():
            with self.subTest(service=service):
                self.assertEqual(ports[service], [prefix + mapping])


if __name__ == "__main__":
    unittest.main()

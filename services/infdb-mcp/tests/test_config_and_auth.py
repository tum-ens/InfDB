"""Fail-closed settings and HTTP authentication; no sockets or external calls."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import Settings
from http_auth import BearerAuth


class ConfigurationTest(unittest.TestCase):
    def setUp(self):
        self.env = {
            "SERVICES_MCP_DB_HOST": "db",
            "SERVICES_MCP_DB_NAME": "infdb",
            "SERVICES_MCP_DB_ROLE": "reader",
            "SERVICES_MCP_DB_PASSWORD": "test-password",
        }

    def test_stdio_does_not_require_http_token(self):
        settings = Settings.from_env("stdio", self.env)
        self.assertEqual(settings.db_role, "reader")
        self.assertEqual(settings.http_host, "127.0.0.1")

    def test_http_requires_strong_preconfigured_token(self):
        for token in ("", "short", " " * 32, "é" * 32):
            with self.subTest(token=token):
                with self.assertRaises(ValueError):
                    Settings.from_env("streamable-http", {**self.env, "SERVICES_MCP_HTTP_TOKEN": token})
        settings = Settings.from_env("streamable-http", {**self.env, "SERVICES_MCP_HTTP_TOKEN": "a" * 32})
        self.assertEqual(settings.http_token, "a" * 32)

    def test_no_admin_credential_fallback(self):
        env = {**self.env, "SERVICES_POSTGRES_USER": "admin", "SERVICES_POSTGRES_PASSWORD": "admin-password"}
        for name in ("SERVICES_MCP_DB_ROLE", "SERVICES_MCP_DB_PASSWORD"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                Settings.from_env("stdio", {**env, name: ""})

    def test_rejects_unbounded_settings_and_wildcard_hosts(self):
        invalid = {
            "SERVICES_MCP_MAX_ROWS": "1001",
            "SERVICES_MCP_STATEMENT_TIMEOUT_MS": "0",
            "SERVICES_MCP_DB_PORT": "invalid",
            "SERVICES_MCP_ALLOWED_HOSTS": "*",
            "SERVICES_MCP_ALLOWED_ORIGINS": "https://*",
        }
        for name, value in invalid.items():
            with self.subTest(name=name), self.assertRaises(ValueError):
                Settings.from_env("stdio", {**self.env, name: value})


class HttpAuthenticationTest(unittest.IsolatedAsyncioTestCase):
    async def request(self, headers, scope_type="http"):
        sent = []
        calls = []

        async def inner(scope, receive, send):
            calls.append(scope)

        async def send(message):
            sent.append(message)

        async def receive():
            raise AssertionError("Authentication must run before the request body is read.")

        app = BearerAuth(inner, "a" * 32)
        await app({"type": scope_type, "headers": headers}, receive, send)
        return sent, calls

    async def test_missing_wrong_and_duplicate_tokens_are_rejected(self):
        for headers in (
            [],
            [(b"authorization", b"Bearer wrong")],
            [(b"authorization", b"Basic " + b"a" * 32)],
            [(b"authorization", b"Bearer " + b"a" * 32)] * 2,
        ):
            with self.subTest(headers=headers):
                sent, calls = await self.request(headers)
                self.assertEqual(sent[0]["status"], 401)
                self.assertFalse(calls)

    async def test_valid_token_delegates_and_scheme_is_case_insensitive(self):
        sent, calls = await self.request([(b"authorization", b"bearer " + b"a" * 32)])
        self.assertFalse(sent)
        self.assertEqual(len(calls), 1)

    async def test_lifespan_is_forwarded_without_http_auth(self):
        sent, calls = await self.request([], "lifespan")
        self.assertFalse(sent)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()

"""Explicit service configuration; never fall back to admin credentials."""

import os
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_role: str
    db_password: str
    max_rows: int = 100
    timeout_ms: int = 5000
    http_host: str = "127.0.0.1"
    http_port: int = 8000
    http_token: str = ""
    allowed_hosts: tuple = ("127.0.0.1:*", "localhost:*")
    allowed_origins: tuple = ("http://127.0.0.1:*", "http://localhost:*")

    @classmethod
    def from_env(cls, transport, environ=None):
        env = os.environ if environ is None else environ

        def required(name):
            value = env.get(name, "")
            if not value:
                raise ValueError(f"{name} is required.")
            return value

        def integer(name, default, maximum):
            try:
                value = int(env.get(name, str(default)))
            except ValueError:
                raise ValueError(f"{name} must be an integer.") from None
            if not 1 <= value <= maximum:
                raise ValueError(f"{name} must be between 1 and {maximum}.")
            return value

        def allowlist(name, default):
            values = tuple(value.strip() for value in env.get(name, default).split(",") if value.strip())
            if not values or any("*" in value.removesuffix(":*") for value in values):
                raise ValueError(f"{name} needs explicit entries; only a wildcard port is supported.")
            return values

        token = env.get("SERVICES_MCP_HTTP_TOKEN", "")
        if transport == "streamable-http" and not re.fullmatch(r"[A-Za-z0-9_-]{32,}", token):
            raise ValueError("SERVICES_MCP_HTTP_TOKEN needs at least 32 URL-safe characters for HTTP.")
        return cls(
            db_host=required("SERVICES_MCP_DB_HOST"),
            db_port=integer("SERVICES_MCP_DB_PORT", 5432, 65535),
            db_name=required("SERVICES_MCP_DB_NAME"),
            db_role=required("SERVICES_MCP_DB_ROLE"),
            db_password=required("SERVICES_MCP_DB_PASSWORD"),
            max_rows=integer("SERVICES_MCP_MAX_ROWS", 100, 1000),
            timeout_ms=integer("SERVICES_MCP_STATEMENT_TIMEOUT_MS", 5000, 30000),
            http_host=env.get("SERVICES_MCP_HTTP_HOST", "127.0.0.1"),
            http_port=integer("SERVICES_MCP_HTTP_PORT", 8000, 65535),
            http_token=token,
            allowed_hosts=allowlist("SERVICES_MCP_ALLOWED_HOSTS", "127.0.0.1:*,localhost:*"),
            allowed_origins=allowlist(
                "SERVICES_MCP_ALLOWED_ORIGINS", "http://127.0.0.1:*,http://localhost:*"
            ),
        )

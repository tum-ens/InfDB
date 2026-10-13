"""A broken production import must fail collection, even with an optional SDK."""

import builtins
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class ServerImportTest(unittest.TestCase):
    def test_installed_sdk_does_not_hide_missing_production_modules(self):
        source = Path(__file__).with_name("test_server.py")
        imports = source.read_text().split("@unittest.skipIf", 1)[0]
        real_import = builtins.__import__

        for missing in ("server", "unexpected_server_dependency"):

            def import_module(name, *args, missing=missing, **kwargs):
                if name == "httpx":
                    return SimpleNamespace()
                if name == "mcp.server.mcpserver.exceptions":
                    return SimpleNamespace(ToolError=Exception)
                if name == "mcp.server.transport_security":
                    return SimpleNamespace(TransportSecuritySettings=object)
                if name == "server":
                    raise ModuleNotFoundError("missing production import", name=missing)
                return real_import(name, *args, **kwargs)

            with self.subTest(missing=missing), patch("builtins.__import__", side_effect=import_module):
                with self.assertRaises(ModuleNotFoundError) as caught:
                    exec(compile(imports, str(source), "exec"), {"__file__": str(source)})
                self.assertEqual(caught.exception.name, missing)


if __name__ == "__main__":
    unittest.main()

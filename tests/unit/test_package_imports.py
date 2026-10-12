"""Check public imports in fresh interpreters without connecting to a database."""

import subprocess
import sys

import pytest


def test_pyinfdb_import_does_not_warn():
    subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", "from pyinfdb import InfDB"],
        check=True,
    )


@pytest.mark.parametrize("first_import", ["infdb", "infdb.config", "pyinfdb"])
def test_legacy_import_reexports_same_objects_and_warns(first_import):
    code = f"""
import importlib
import warnings

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always", DeprecationWarning)
    importlib.import_module({first_import!r})
    import infdb
    import pyinfdb
    from infdb import InfDB, InfdbClient, InfdbConfig, InfdbLogger
    from infdb.client import InfdbClient as LegacyClient
    from infdb.config import InfdbConfig as LegacyConfig
    from infdb.infdb import InfDB as LegacyInfDB
    from infdb.logger import InfdbLogger as LegacyLogger

assert InfDB is LegacyInfDB is pyinfdb.InfDB
assert InfdbClient is LegacyClient is pyinfdb.InfdbClient
assert InfdbConfig is LegacyConfig is pyinfdb.InfdbConfig
assert InfdbLogger is LegacyLogger is pyinfdb.InfdbLogger
for name in ("client", "config", "infdb", "logger"):
    assert importlib.import_module("infdb." + name) is importlib.import_module("pyinfdb." + name)
    assert getattr(infdb, name) is getattr(pyinfdb, name)
assert infdb.__all__ == pyinfdb.__all__
assert len(caught) == 1, caught
assert caught[0].category is DeprecationWarning
assert "use pyinfdb" in str(caught[0].message)
"""
    subprocess.run([sys.executable, "-c", code], check=True)

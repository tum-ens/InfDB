"""Minimal Sunpot compatibility with the public package, without a live database."""

import importlib
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock, patch

from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[2]


def test_modules_import_without_legacy_core_or_database_configuration():
    result = subprocess.run(
        [sys.executable, "-c", "import tools.sunpot.exporter; import tools.sunpot.importer"],
        cwd=ROOT,
        env=dict(os.environ, PYTHONPATH=f"{ROOT}:{ROOT / 'src/infdb_package'}"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_import_uses_public_configuration_and_preserves_target_password(tmp_path, monkeypatch):
    module = importlib.import_module("tools.sunpot.importer")
    monkeypatch.setattr(module, "INPUT_DIR", str(tmp_path))
    params = {
        "user": "writer",
        "password": "test:pw@/",
        "host": "db",
        "exposed_port": "5432",
        "db": "citydb",
        "epsg": "25832",
    }
    config = Mock()
    config.get_db_parameters.return_value = params
    with patch.object(module, "InfdbConfig", return_value=config), patch.object(module, "create_engine") as engine:
        module.import_to_v5()
    config.get_db_parameters.assert_called_once_with("postgres")
    assert make_url(engine.call_args.args[0]).password == params["password"]
    assert make_url(engine.call_args.args[0]).database == "citydb"
    engine.return_value.begin.assert_called_once()

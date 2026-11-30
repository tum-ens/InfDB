"""Unit tests for tools/web-urbs/src/web_urbs.py and compose wiring (MR !138)."""

from __future__ import annotations

import importlib.util
import logging
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def _load_web_urbs_module():
    spec = importlib.util.spec_from_file_location(
        "web_urbs_module",
        ROOT / "tools/web-urbs/src/web_urbs.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_compose_includes_tracked_web_urbs_compose() -> None:
    tools_compose = yaml.safe_load((ROOT / "tools/compose.yml").read_text(encoding="utf-8"))
    assert "web-urbs/compose.yml" in tools_compose["include"]
    tracked = subprocess.run(
        ["git", "ls-files", "tools/web-urbs/compose.yml"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert tracked == "tools/web-urbs/compose.yml"
    web_urbs_compose = yaml.safe_load((ROOT / "tools/web-urbs/compose.yml").read_text(encoding="utf-8"))
    svc = web_urbs_compose["services"]["web-urbs"]
    assert "profiles" in svc
    assert "depends_on" not in svc
    env = svc["environment"]
    env_keys = {item.split("=", 1)[0] for item in env} if isinstance(env, list) else set(env)
    required_db_keys = {
        "SERVICES_POSTGRES_HOST",
        "SERVICES_POSTGRES_EXPOSED_PORT",
        "SERVICES_POSTGRES_DB",
        "SERVICES_POSTGRES_USER",
        "SERVICES_POSTGRES_PASSWORD",
    }
    assert required_db_keys <= env_keys
    # Container DB host must default to host.docker.internal via SERVICES_POSTGRES_HOST and
    # never inherit the host-side INFDB_BENCHMARK_DB_HOST (which may be localhost).
    assert isinstance(env, dict)
    assert env["SERVICES_POSTGRES_HOST"] == "${SERVICES_POSTGRES_HOST:-host.docker.internal}"
    assert "INFDB_BENCHMARK_DB_HOST" not in env["SERVICES_POSTGRES_HOST"]
    readme_text = (ROOT / "tools/web-urbs/README.md").read_text(encoding="utf-8")
    assert "--env-file .env" in readme_text


def test_no_junk_or_hardcoded_demo_files_present() -> None:
    assert not (ROOT / "tools/web-urbs/src/demo.py").exists()
    assert not (ROOT / "tools/web-urbs/sql/00_cleanup.sql").exists()
    assert not (ROOT / "tools/web-urbs/data/urbs_input.json").exists()
    assert not (ROOT / "tools/web-urbs/data/urbs_input.urbs").exists()
    assert not (ROOT / "configs/config-infdb-import.yml - Copy.template").exists()


def test_quote_ident_rejects_colon_and_empty() -> None:
    mod = _load_web_urbs_module()
    assert mod._quote_ident("buildings") == '"buildings"'
    with pytest.raises(ValueError):
        mod._quote_ident("bad:bind")
    with pytest.raises(ValueError):
        mod._quote_ident("")


def test_to_english_name_transliterates_german_characters() -> None:
    mod = _load_web_urbs_module()
    assert mod._to_english_name("München-Gießen Ölbronn") == "Muenchen-Giessen Oelbronn"


def test_align_hourly_timeseries_raises_on_missing_hour() -> None:
    mod = _load_web_urbs_module()
    df = pd.DataFrame(
        {
            "time": ["2023-01-01T00:00:00Z", "2023-01-01T02:00:00Z"],
            "heating_load[MW]": [1.5, 2.5],
        }
    )
    with pytest.raises(ValueError, match="Incomplete heat demand timeseries: 1 of 3"):
        mod._align_hourly_timeseries(df, "2023-01-01T00:00:00Z", "2023-01-01T03:00:00Z")


def test_align_hourly_timeseries_complete_grid_and_optional_fill() -> None:
    mod = _load_web_urbs_module()
    df_complete = pd.DataFrame(
        {
            "time": ["2023-01-01T00:00:00Z", "2023-01-01T01:00:00Z", "2023-01-01T02:00:00Z"],
            "heating_load[MW]": [1.0, 2.0, 3.0],
        }
    )
    assert mod._align_hourly_timeseries(df_complete, "2023-01-01T00:00:00Z", "2023-01-01T03:00:00Z") == [
        0.0,
        1.0,
        2.0,
        3.0,
    ]

    df_gap = df_complete.drop(index=1)
    assert mod._align_hourly_timeseries(
        df_gap, "2023-01-01T00:00:00Z", "2023-01-01T03:00:00Z", fill_missing_hours=0.0
    ) == [0.0, 1.0, 0.0, 3.0]


def test_get_site_location_binds_params_and_disposes_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_web_urbs_module()
    captured: dict[str, object] = {}

    def fake_read_sql(sql, engine, params=None):
        captured["sql"] = str(sql)
        captured["params"] = params
        return pd.DataFrame({"name": ["Gräfelfing"], "lat": [48.12], "lon": [11.43]})

    monkeypatch.setattr(mod.pd, "read_sql", fake_read_sql)

    engine = MagicMock()
    client = MagicMock()
    client.get_db_engine.return_value = engine
    ctx = MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False

    infdb = MagicMock()
    infdb.get_logger.return_value = logging.getLogger("test_web_urbs")
    infdb.get_toolname.return_value = "web-urbs"
    infdb.connect.return_value = ctx
    infdb.get_config_value.return_value = {
        "schema": "opendata",
        "table": "bkg_vg5000_gem",
        "ags-column": "ags",
        "name-column": "gen",
        "geom-column": "geom",
        "wgs84-epsg": 4326,
    }

    res = mod.get_site_location(infdb, "09184120'; DROP TABLE x;--")
    assert res == {"name": "Graefelfing", "lat": 48.12, "lon": 11.43}
    assert "DROP TABLE" not in str(captured["sql"])
    assert ":ags" in str(captured["sql"])
    assert captured["params"] == {"wgs84_epsg": 4326, "ags": "09184120'; DROP TABLE x;--"}
    engine.dispose.assert_called_once()


def test_get_heat_demand_uses_utc_bounds_and_equality_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_web_urbs_module()
    captured: dict[str, object] = {}

    def fake_read_sql(sql, engine, params=None):
        captured["sql"] = str(sql)
        captured["params"] = params
        return pd.DataFrame(
            {
                "time": ["2023-01-01T00:00:00+00:00", "2023-01-01T01:00:00+00:00"],
                "heating_load[MW]": [0.5, 0.75],
            }
        )

    monkeypatch.setattr(mod.pd, "read_sql", fake_read_sql)

    engine = MagicMock()
    client = MagicMock()
    client.get_db_engine.return_value = engine
    ctx = MagicMock()
    ctx.__enter__.return_value = client
    ctx.__exit__.return_value = False

    cfg_map = {
        ("web-urbs", "data", "input", "heat-demand"): {
            "schema": "ro_heat",
            "data-table": "entise_ts_data",
            "metadata-table": "entise_ts_metadata",
            "series-name": "ro_heat_heating_load",
            "unit-divisor": 1000000.0,
        },
        ("web-urbs", "data", "input", "buildings"): {
            "schema": "basedata",
            "table": "buildings",
            "id-column": "objectid",
            "gemeindeschluessel-column": "gemeindeschluessel",
        },
        ("web-urbs", "data", "period"): {
            "start": "2023-01-01",
            "end": "2023-01-01T02:00:00",
        },
    }

    infdb = MagicMock()
    infdb.get_logger.return_value = logging.getLogger("test_web_urbs")
    infdb.get_toolname.return_value = "web-urbs"
    infdb.connect.return_value = ctx
    infdb.get_config_value.side_effect = lambda keys: cfg_map[tuple(keys)]

    demand = mod.get_heat_demand(infdb, "09184120")
    assert demand == [0.0, 0.5, 0.75]
    assert "LIKE" not in str(captured["sql"])
    assert "= :ags" in str(captured["sql"])
    params = captured["params"]
    assert isinstance(params, dict)
    assert params["period_start"] == "2023-01-01T00:00:00+00:00"
    assert params["period_end"] == "2023-01-01T02:00:00+00:00"
    engine.dispose.assert_called_once()

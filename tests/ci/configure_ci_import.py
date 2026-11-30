"""Configure an isolated infdb-import instance for CI end-to-end runs."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Sequence

import yaml


def configure_import_config(
    configs_dir: Path,
    scope: str,
    sources: Sequence[str],
    *,
    openmeteo_start: str | None = None,
    openmeteo_end: str | None = None,
    openmeteo_vars: Sequence[str] | None = None,
    multiprocessing_active: bool = False,
) -> Path:
    """Write ``config-infdb-import.yml`` from its template with only selected sources enabled."""
    if not scope.strip():
        raise ValueError("scope must be a non-empty AGS or LIKE pattern")
    enabled = {src.strip() for src in sources if src.strip()}
    if not enabled:
        raise ValueError("at least one import source must be enabled")

    template_path = configs_dir / "config-infdb-import.yml.template"
    config: dict[str, Any] = yaml.safe_load(template_path.read_text(encoding="utf-8"))
    importer = config["infdb-import"]
    importer["scope"] = [scope.strip()]
    importer["multiproccesing"]["status"] = "active" if multiprocessing_active else "not-active"

    all_sources: dict[str, Any] = importer["sources"]
    unknown = sorted(enabled - set(all_sources))
    if unknown:
        raise ValueError(f"Unknown import source(s): {', '.join(unknown)}")

    for name, source_cfg in all_sources.items():
        source_cfg["status"] = "active" if name in enabled else "not-active"

    if "openmeteo" in enabled:
        om_cfg = all_sources["openmeteo"]
        if openmeteo_start is not None:
            om_cfg["timing"]["start_time"] = openmeteo_start
        if openmeteo_end is not None:
            om_cfg["timing"]["end_time"] = openmeteo_end
        if openmeteo_vars:
            om_cfg["data"] = list(openmeteo_vars)

    out_path = configs_dir / "config-infdb-import.yml"
    out_path.write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return out_path


def configure_importer_uv_cache(
    compose_path: Path,
    cache_volume: str,
    instance_name: str,
) -> None:
    """Mount a disposable CI UV cache volume so the importer avoids rewriting bind-mounted .venv."""
    if not cache_volume.startswith("infdb-ci-"):
        raise ValueError("cache_volume must start with 'infdb-ci-'")
    if not instance_name.strip() or "/" in instance_name:
        raise ValueError("instance_name must be a simple identifier")

    compose: dict[str, Any] = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    service = compose["services"]["infdb-import"]
    settings = {
        "UV_CACHE_DIR": "/opt/infdb-ci-python/cache",
        "UV_PROJECT_ENVIRONMENT": f"/opt/infdb-ci-python/venv-{instance_name}",
        "UV_LINK_MODE": "hardlink",
    }

    environment = service.get("environment", [])
    if isinstance(environment, dict):
        environment.update(settings)
        service["environment"] = environment
    elif isinstance(environment, list):
        filtered = [entry for entry in environment if str(entry).split("=", 1)[0] not in settings]
        service["environment"] = filtered + [f"{k}={v}" for k, v in settings.items()]
    else:
        raise ValueError("Unsupported importer environment format")

    volumes: list[str] = list(service.get("volumes", []))
    mount = "ci-uv-cache:/opt/infdb-ci-python"
    if mount not in volumes:
        volumes.append(mount)
    service["volumes"] = volumes

    compose.setdefault("volumes", {})["ci-uv-cache"] = {
        "external": True,
        "name": cache_volume,
    }
    compose_path.write_text(yaml.safe_dump(compose, sort_keys=False), encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configs", type=Path, required=True, help="Path to instance configs/ directory")
    parser.add_argument("--scope", required=True, help="Municipality AGS scope (e.g. 09185149)")
    parser.add_argument("--sources", required=True, help="Comma-separated sources to enable (e.g. bkg,tabula)")
    parser.add_argument("--openmeteo-start", default=None, help="Override openmeteo timing.start_time")
    parser.add_argument("--openmeteo-end", default=None, help="Override openmeteo timing.end_time")
    parser.add_argument("--openmeteo-vars", default=None, help="Comma-separated openmeteo variables")
    parser.add_argument("--uv-cache-volume", default=None, help="Optional CI UV cache Docker volume name")
    parser.add_argument("--instance", default="a", help="Instance name for per-instance UV venv")
    args = parser.parse_args(argv)

    om_vars = [v.strip() for v in args.openmeteo_vars.split(",") if v.strip()] if args.openmeteo_vars else None
    configure_import_config(
        args.configs,
        args.scope,
        args.sources.split(","),
        openmeteo_start=args.openmeteo_start,
        openmeteo_end=args.openmeteo_end,
        openmeteo_vars=om_vars,
    )
    if args.uv_cache_volume:
        compose_path = args.configs.parent / "services" / "infdb-import" / "compose.yml"
        configure_importer_uv_cache(compose_path, args.uv_cache_volume, args.instance)


if __name__ == "__main__":
    main()

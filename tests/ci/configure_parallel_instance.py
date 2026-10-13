"""Configure only disposable parallel-test copies and their shared dependency cache."""

import argparse
from pathlib import Path

import yaml


def configure(configs: Path, scope: str, sources: list[str], cache_volume: str, instance: str) -> None:
    if not cache_volume.startswith("infdb-ci-") or instance not in ("a", "b"):
        raise ValueError("Parallel cache and instance must belong to the CI test")
    template = configs / "config-infdb-import.yml.template"
    config = yaml.safe_load(template.read_text())
    importer = config["infdb-import"]
    importer["scope"] = [scope]
    for name, source in importer["sources"].items():
        source["status"] = "active" if name in sources else "not-active"
    (configs / "config-infdb-import.yml").write_text(yaml.safe_dump(config, sort_keys=False, allow_unicode=True))

    path = configs.parent / "services/infdb-import/compose.yml"
    compose = yaml.safe_load(path.read_text())
    service = compose["services"]["infdb-import"]
    settings = {
        "UV_CACHE_DIR": "/opt/infdb-ci-python/cache",
        "UV_PROJECT_ENVIRONMENT": f"/opt/infdb-ci-python/venv-{instance}",
        "UV_LINK_MODE": "hardlink",
    }
    environment = service.get("environment", [])
    if isinstance(environment, dict):
        environment.update(settings)
        service["environment"] = environment
    elif isinstance(environment, list):
        service["environment"] = [entry for entry in environment if entry.split("=", 1)[0] not in settings] + [
            f"{key}={value}" for key, value in settings.items()
        ]
    else:
        raise ValueError("Unsupported importer environment configuration")
    service.setdefault("volumes", []).append("ci-uv-cache:/opt/infdb-ci-python")
    compose.setdefault("volumes", {})["ci-uv-cache"] = {"external": True, "name": cache_volume}
    path.write_text(yaml.safe_dump(compose, sort_keys=False))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configs", type=Path, required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--sources", required=True)
    parser.add_argument("--uv-cache-volume", required=True)
    parser.add_argument("--instance", choices=("a", "b"), required=True)
    args = parser.parse_args()
    configure(args.configs, args.scope, args.sources.split(","), args.uv_cache_volume, args.instance)


if __name__ == "__main__":
    main()

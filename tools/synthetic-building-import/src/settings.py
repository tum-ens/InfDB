"""Read and validate centralized environment and scope settings."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

AGE_COLUMNS = (
    "p_age_pre1919",
    "p_age_1919_1948",
    "p_age_1949_1978",
    "p_age_1979_1990",
    "p_age_1991_2000",
    "p_age_2001_2010",
    "p_age_2011_2019",
    "p_age_2020_plus",
)
HEAT_COLUMNS = ("p_heat_gas", "p_heat_oil_coal", "p_heat_district", "p_heat_other")
COLUMNS = ("building_uid", "citygml_id", "lod2_id", "tile_id", *AGE_COLUMNS, *HEAT_COLUMNS)


@dataclass(frozen=True)
class Settings:
    """Configuration shared by the downloader and database importer."""

    mode: str
    record_id: str
    filename: str
    token: str = field(repr=False)
    base_url: str
    layer: str
    data_dir: Path
    refresh: bool
    schema: str
    patterns: tuple[str, ...]
    database: dict[str, str] = field(repr=False)

    @classmethod
    def from_env(cls) -> "Settings":
        """Load configuration, rejecting missing or unsafe settings before I/O."""
        mode = os.getenv("SYNTHETIC_ZENODO_MODE", "published")
        record_id = os.getenv("SYNTHETIC_ZENODO_RECORD_ID", "")
        filename = os.getenv("SYNTHETIC_ZENODO_FILENAME", "")
        token = os.getenv("SYNTHETIC_ZENODO_TOKEN", "")
        base_url = os.getenv("SYNTHETIC_ZENODO_BASE_URL", "https://zenodo.org").rstrip("/")
        if mode not in {"published", "draft"} or not re.fullmatch(r"[0-9]+", record_id):
            raise ValueError("Set a numeric SYNTHETIC_ZENODO_RECORD_ID and mode published or draft")
        if not filename or Path(filename).name != filename or "\\" in filename:
            raise ValueError("SYNTHETIC_ZENODO_FILENAME must be a filename without directories")
        if not filename.endswith((".gpkg", ".gpkg.zip")):
            raise ValueError("Expected a .gpkg or .gpkg.zip Zenodo file")
        if base_url not in {"https://zenodo.org", "https://sandbox.zenodo.org"}:
            raise ValueError("Only the official Zenodo and Sandbox HTTPS hosts are supported")
        if mode == "draft" and not token:
            raise ValueError("Draft downloads require SYNTHETIC_ZENODO_TOKEN")
        config = Path(os.getenv("SYNTHETIC_IMPORT_CONFIG", "configs/config-infdb-import.yml"))
        raw = os.getenv("AGS", "").strip()
        if raw:
            scope = raw.split(",")
        else:
            with config.open() as handle:
                scope = yaml.safe_load(handle)["infdb-import"]["scope"]
        if isinstance(scope, str):
            scope = [scope]
        if not scope or any(not isinstance(item, str) or not item.strip() for item in scope):
            raise ValueError("Scope must contain quoted AGS strings, preserving leading zeros")
        patterns = tuple(item.strip() if "%" in item or "_" in item else item.strip() + "%" for item in scope)
        if any(not re.fullmatch(r"[0-9%_]+", item) for item in patterns):
            raise ValueError("Scope supports only AGS digits and SQL LIKE wildcards % and _")
        schema = os.getenv("SYNTHETIC_DB_SCHEMA", "synthetic_building_energy")
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
            raise ValueError("Invalid SYNTHETIC_DB_SCHEMA")
        refresh = os.getenv("SYNTHETIC_REFRESH", "false").lower()
        if refresh not in {"true", "false"}:
            raise ValueError("SYNTHETIC_REFRESH must be true or false")
        database = {
            key: os.environ[f"SERVICES_POSTGRES_{name}"]
            for key, name in {
                "host": "HOST",
                "port": "EXPOSED_PORT",
                "dbname": "DB",
                "user": "USER",
                "password": "PASSWORD",
            }.items()
        }
        return cls(
            mode,
            record_id,
            filename,
            token,
            base_url,
            os.getenv("SYNTHETIC_GPKG_LAYER", "building_probabilities"),
            Path(os.getenv("SYNTHETIC_DATA_DIR", "data/synthetic-building-import")),
            refresh == "true",
            schema,
            patterns,
            database,
        )

"""Stateful LoD2 CityGML downloader and 3DCityDB importer."""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from zipfile import BadZipFile, ZipFile
import sys
import xml.sax
from datetime import datetime
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile

from pyinfdb import InfDB
from shapely import wkt as shapely_wkt
from shapely.geometry import box

from . import utils
from .import_state import ImportMode, ImportStage, ImportState

LOADER_NAME = "lod2"
CONFIG_PATH = ("../configs/config-infdb-import.yml")
CITYDB_SCHEMA = "citydb"
HELPER_SCHEMA = "building_helpers"
STAGE_ORDER = (
    ImportStage.SETUP,
    ImportStage.DOWNLOAD,
    ImportStage.MODIFY,
    ImportStage.IMPORT,
)


# Generic helpers
def _write_json(path: Path, value: Any) -> None:
    """Write manifests atomically to avoid leaving partially written state."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
    os.replace(temporary, path)


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)

def _urls_to_local_citygml_paths(urls: list[str], gml_path: str, log) -> list[str]:
    """Resolve current-run URLs to existing local CityGML file paths.

    Supports:
    - direct .gml files
    - .zip files containing .gml files

    Important:
    This function only resolves files belonging to the current URL list.
    It does not import every file in the shared CityGML folder.
    """
    local_files = []
    missing_files = []

    for url in urls:
        filename = os.path.basename(url)
        local_path = os.path.join(gml_path, filename)

        if not os.path.isfile(local_path):
            local_path = os.path.join(
                gml_path, unquote(filename)
            )  # E.g. to interpret %20 in url as space when downloading from Geoportal Hessen

        if not os.path.isfile(local_path):
            missing_files.append(local_path)
            continue

        # An aria2 control file next to the file means the download did not finish
        # (e.g. interrupted while replacing an older version): never import it.
        if os.path.exists(local_path + ".aria2"):
            log.warning("LoD2: incomplete download, skipping: %s", local_path)
            continue

        if filename.lower().endswith(".gml"):
            local_files.append(local_path)
            continue

        if filename.lower().endswith(".zip"):
            try:
                # An extracted file is stamped with its zip's mtime (the server's Last-Modified,
                # set by aria2 --remote-time). A re-released zip therefore never reuses an
                # older extraction.
                zip_mtime = int(os.path.getmtime(local_path))

                with ZipFile(local_path, "r") as zf:
                    gml_members = [member for member in zf.namelist() if member.lower().endswith(".gml")]

                    if not gml_members:
                        log.warning("LoD2 ZIP contains no GML files: %s", local_path)
                        continue

                    for member in gml_members:
                        extracted_filename = os.path.basename(member)

                        if not extracted_filename:
                            continue

                        extracted_path = os.path.join(gml_path, extracted_filename)

                        if not os.path.isfile(extracted_path) or int(os.path.getmtime(extracted_path)) != zip_mtime:
                            with zf.open(member) as src, open(extracted_path, "wb") as dst:
                                dst.write(src.read())
                            os.utime(extracted_path, (zip_mtime, zip_mtime))

                        local_files.append(extracted_path)

            except BadZipFile:
                log.warning("LoD2 invalid ZIP file: %s", local_path)

            continue

        log.warning("LoD2 unsupported file type: %s", local_path)

    if missing_files:
        log.warning("LoD2: %d expected files are missing after download.", len(missing_files))
        for path in missing_files[:20]:
            log.warning("Missing file: %s", path)
        if len(missing_files) > 20:
            log.warning("... and %d more missing files.", len(missing_files) - 20)

    return sorted(set(local_files))


def _is_valid_xml(path: str) -> bool:
    """Return True if the file is well-formed XML (streamed, so large GML files are fine)."""
    try:
        xml.sax.parse(path, xml.sax.ContentHandler())
        return True
    except Exception:
        return False


def _chunk_list(items: list[str], chunk_size: int) -> list[list[str]]:
    """Split items into fixed-size chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be > 0")

    return [items[i : i + chunk_size] for i in range(0, len(items), chunk_size)]


def _import_lod2_batch(
    batch_files: list[str],
    tool_name: str,
    batch_index: int,
    total_batches: int,
) -> list[str]:
    """Import one batch of GML files directly with citydb. Returns the files that were not imported."""
    try:
        infdb = InfDB(tool_name=tool_name, config_path="../configs/config-infdb-import.yml")
        log = infdb.get_worker_logger()

        if not batch_files:
            log.info("LoD2 batch %d/%d: empty batch, skipping.", batch_index, total_batches)
            return []

        source_cfg = [infdb.get_toolname(), "sources", "lod2"]
        params = infdb.get_db_parameters_dict()
        import_mode = infdb.get_config_value(source_cfg + ["import-mode"]) or "skip"

        log.info(
            "LoD2 batch %d/%d: importing %d files.",
            batch_index,
            total_batches,
            len(batch_files),
        )

        def run_citydb(files: list[str], mode: str) -> int:
            return utils.do_cmd(
                infdb,
                [
                    "citydb",
                    "import",
                    "citygml",
                    "-H",
                    params["host"],
                    "-d",
                    params["db"],
                    "-u",
                    params["user"],
                    "-p",
                    params["password"],
                    "-P",
                    str(params["exposed_port"]),
                    f"--import-mode={mode}",
                    *files,
                ],
            )

        return_code = run_citydb(batch_files, import_mode)

        if return_code != 0:
            # citydb aborts the batch at the first unreadable file, so all files after it
            # are not imported. Log the broken files and import the remaining ones.
            # The batch still counts as failed.
            bad_files = {f for f in batch_files if not _is_valid_xml(f)}
            for f in sorted(bad_files):
                log.error("LoD2 batch %d/%d: invalid XML, not imported: %s", batch_index, total_batches, f)

            good_files = [f for f in batch_files if f not in bad_files]
            if bad_files and good_files:
                # import_all would duplicate the files the failed run already imported
                return_code = run_citydb(good_files, "skip" if import_mode == "import_all" else import_mode)

            if return_code != 0:
                log.error(
                    "LoD2 batch %d/%d failed with return code %d.",
                    batch_index,
                    total_batches,
                    return_code,
                )
                return batch_files
            return sorted(bad_files)

        log.info("LoD2 batch %d/%d imported successfully.", batch_index, total_batches)
        return []

    except Exception:
        if "log" in locals():
            log.exception("LoD2 batch %d/%d failed unexpectedly.", batch_index, total_batches)
        return batch_files

def _get_config(infdb: InfDB) -> dict[str, Any]:
    """Collect loader paths, regional settings, import mode, and output names."""
    source = [infdb.get_toolname(), "sources", LOADER_NAME]
    lod2_path = Path(infdb.get_config_path(source + ["path", "lod2"], type="loader"))
    gml_path = Path(infdb.get_config_path(source + ["path", "gml"], type="loader"))
    regions = {
        "nrw": infdb.get_config_value(source + ["nrw"]) or {},
        "bavaria": infdb.get_config_value(source + ["bavaria"]) or {},
        "baden_wuerttemberg": infdb.get_config_value(
            source + ["baden_wuerttemberg"]
        ) or {},
        "hesse_bergstrasse": infdb.get_config_value(
            source + ["hesse_bergstrasse"]
        ) or {},
    }
    return {
        "lod2_path": lod2_path,
        "gml_path": gml_path,
        "extract_path": lod2_path / "extracted",
        "state_file": lod2_path / "import_state.json",
        "url_manifest": lod2_path / "url_manifest.json",
        "download_manifest": lod2_path / "download_manifest.json",
        "gml_manifest": lod2_path / "gml_manifest.json",
        "aria2_urls": lod2_path / "aria2_urls.txt",
        "regions": regions,
        "scope": infdb.get_config_value([infdb.get_toolname(), "scope"]) or [],
        "import_mode": str(
            infdb.get_config_value(source + ["import-mode"]) or "skip"
        ).lower(),
        "output_schema": str(
            infdb.get_config_value(source + ["schema"]) or "opendata"
        ),
        "table_name": str(
            infdb.get_config_value(source + ["table_name"]) or "building"
        ),
    }

def _fingerprint(value: Any) -> str:
    """Hash normalized JSON for detecting selection/configuration changes."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _remove_owned_tree(path: Path) -> None:
    """Remove a loader directory, but never allow deletion of a filesystem root."""
    resolved = path.resolve()
    if resolved == Path(resolved.anchor):
        raise ValueError(f"Refusing to remove filesystem root: {resolved}")
    if path.exists():
        shutil.rmtree(path)


def _invalidate_from(
    state: ImportState,
    stage: ImportStage,
    infdb: InfDB,
    gml_files: list[str],
    batch_size: int = 200,
    processes: int | None = None,
) -> bool:
    """Import current-run GML files in parallel batches."""
    log = infdb.get_worker_logger()

    if not gml_files:
        log.warning("LoD2: no GML files to import.")
        return True

    batches = _chunk_list(gml_files, batch_size)
    total_batches = len(batches)

    if processes is None:
        processes = utils.get_number_processes(infdb)

    processes = max(1, min(processes, total_batches))

    log.info(
        "LoD2: importing %d files in %d batches with %d worker(s).",
        len(gml_files),
        total_batches,
        processes,
    )

    with mp.Pool(processes=processes) as pool:
        results = pool.starmap(
            _import_lod2_batch,
            [(batch, infdb.get_toolname(), i + 1, total_batches) for i, batch in enumerate(batches)],
        )
    not_imported = [f for failed in results for f in failed]
    if not_imported:
        log.error(
            "LoD2: %d of %d files imported, %d NOT imported (check them at the data provider): %s",
            len(gml_files) - len(not_imported),
            len(gml_files),
            len(not_imported),
            ", ".join(os.path.basename(f) for f in sorted(not_imported)),
        )
    return not not_imported


def _selection_signature(cfg: dict[str, Any]) -> dict[str, Any]:
    """Settings that determine which regional tiles are downloaded."""
    return {"regions": cfg["regions"], "scope": cfg["scope"]}


def _setup(cfg: dict[str, Any]) -> None:
    cfg["lod2_path"].mkdir(parents=True, exist_ok=True)
    cfg["gml_path"].mkdir(parents=True, exist_ok=True)
    cfg["extract_path"].mkdir(parents=True, exist_ok=True)


# URL construction
def _iter_tile_origins_for_geom(
    geom,
    tile_size_m: int,
    offset_x_m: int = 0,
    offset_y_m: int = 0,
):
    """Yield grid origins whose tile polygons intersect the requested geometry."""
    minx, miny, maxx, maxy = geom.bounds
    start_x = int((minx - offset_x_m) // tile_size_m) * tile_size_m + offset_x_m
    start_y = int((miny - offset_y_m) // tile_size_m) * tile_size_m + offset_y_m
    end_x = int((maxx - offset_x_m) // tile_size_m) * tile_size_m + offset_x_m
    end_y = int((maxy - offset_y_m) // tile_size_m) * tile_size_m + offset_y_m

    for x in range(start_x, end_x + tile_size_m, tile_size_m):
        for y in range(start_y, end_y + tile_size_m, tile_size_m):
            cell = box(x, y, x + tile_size_m, y + tile_size_m)
            if geom.intersects(cell):
                yield x, y


def _build_urls_for_region(region_name: str, region_cfg: dict, infdb: InfDB, log) -> list[str]:
    """Build all tiled dataset URLs for one region based on the scoped geometry.

    This helper is intentionally generic so it can be reused for multiple
    tiled OpenData sources, for example:
      - LoD2 NRW
      - LoD2 Bavaria
      - LoD2 Baden-Württemberg

    Expected config keys in region_cfg:
      - status: "active" / "not-active"
      - state_prefix: AGS prefix used to resolve the clip geometry
      - base_url: URL prefix of the tiled dataset
      - tile_size_m: tile size in meters
      - filename_template: filename pattern using:
            {e_km} = easting in km
            {n_km} = northing in km

    Optional config keys:
      - tile_origin_offset_x_m
      - tile_origin_offset_y_m
    """
    if region_cfg.get("status") != "active":
        log.info("%s: inactive, skipping.", region_name)
        return []

    state_prefix = region_cfg.get("state_prefix")
    base_url = str(region_cfg.get("base_url", "")).rstrip("/") + "/"
    tile_size_m = int(region_cfg.get("tile_size_m") or 0)
    offset_x_m = int(region_cfg.get("tile_origin_offset_x_m") or 0)
    offset_y_m = int(region_cfg.get("tile_origin_offset_y_m") or 0)
    template = region_cfg.get("filename_template")

    if not state_prefix or not base_url or not tile_size_m or not template:
        log.warning("%s: incomplete tiled dataset configuration, skipping.", region_name)
        return []

    # Resolve the scoped geometry once for the configured state/region.
    # We use EPSG:25832 because these datasets use meter-based projected tiles.
    clip_wkt, _, _ = utils.get_clip_geometry(
        target_crs=25832,
        infdb=infdb,
        state_prefix=state_prefix,
    )

    if not clip_wkt:
        log.info("%s: no scope geometry resolved for state prefix %s, skipping.", region_name, state_prefix)
        return []

    scope_geom = shapely_wkt.loads(clip_wkt)

    urls = []
    for x, y in _iter_tile_origins_for_geom(
        scope_geom,
        tile_size_m=tile_size_m,
        offset_x_m=offset_x_m,
        offset_y_m=offset_y_m,
    ):
        # Convert tile origin coordinates from meters to kilometer indices,
        # because Bavaria/NRW/BW filenames are based on km grid references.
        fname = template.format(
            e_km=x // 1000,
            n_km=y // 1000,
        )
        urls.append(base_url + fname)

    urls = sorted(set(urls))
    log.info("%s: %d intersecting tiles resolved.", region_name, len(urls))
    return urls



def _build_url_for_hesse_bergstrasse(config: dict, log) -> list[str]:
    """Build the URLs for the Hesse Bergstrasse LoD2 dataset.

    Expected config keys in config:
      - status: "active" / "not-active"
      - base_url: URL with placeholders {date} and {city_name}
    """
    if config.get("status") != "active":
        log.info("Hesse Bergstrasse: inactive, skipping.")
        return []

    base_url = config.get("base_url")
    if not base_url:
        log.warning("Hesse Bergstrasse: incomplete dataset configuration, skipping.")
        return []

    today_str = datetime.today().strftime("%Y%m%d")
    base_url = base_url.replace("{date}", today_str)

    cities = [
        "Abtsteinach",
        "Bensheim",
        "Biblis",
        "Birkenau",
        "Buerstadt",
        "Einhausen",
        "Fuerth",
        "Gorxheimertal",
        "Grasellenbach",
        "Gross-Rohrheim",
        "Heppenheim%20(Bergstrasse)",
        "Hirschhorn%20(Neckar)",
        "Lampertheim",
        "Lautertal%20(Odenwald)",
        "Lindenfels",
        "Lorsch",
        "Moerlenbach",
        "Neckarsteinach",
        "Rimbach",
        "Viernheim",
        "Wald-Michelbach",
        "Zwingenberg",
    ]

    download_urls = []
    for city in cities:
        download_url = base_url.replace("{city_name}", city)
        download_urls.append(download_url)

    return download_urls

def _build_hesse_bergstrasse_urls(
    region_cfg: dict[str, Any],
    logger,
) -> list[str]:
    """Build city-based URLs for the Hesse Bergstrasse dataset."""
    if region_cfg.get("status") != "active":
        logger.info("Hesse Bergstrasse: inactive, skipping.")
        return []
    base_url = region_cfg.get("base_url")
    if not base_url:
        raise ValueError("Hesse Bergstrasse: base_url is missing")

    cities = [
        "Abtsteinach", "Bensheim", "Biblis", "Birkenau", "Buerstadt",
        "Einhausen", "Fuerth", "Gorxheimertal", "Grasellenbach",
        "Gross-Rohrheim", "Heppenheim%20(Bergstrasse)",
        "Hirschhorn%20(Neckar)", "Lampertheim", "Lautertal%20(Odenwald)",
        "Lindenfels", "Lorsch", "Moerlenbach", "Neckarsteinach", "Rimbach",
        "Viernheim", "Wald-Michelbach", "Zwingenberg",
    ]
    date = datetime.now().astimezone().strftime("%Y%m%d")
    return sorted(
        str(base_url).replace("{date}", date).replace("{city_name}", city)
        for city in cities
    )


def _resolve_urls(infdb: InfDB, cfg: dict[str, Any]) -> list[str]:
    """Combine and deduplicate URLs from all configured regions."""
    logger = infdb.get_worker_logger()
    regions = cfg["regions"]
    urls: list[str] = []
    urls.extend(_build_urls_for_region("NRW", regions["nrw"], infdb, logger))
    urls.extend(
        _build_urls_for_region("Bavaria", regions["bavaria"], infdb, logger)
    )
    urls.extend(
        _build_urls_for_region(
            "Baden-Württemberg",
            regions["baden_wuerttemberg"],
            infdb,
            logger,
        )
    )
    urls.extend(_build_hesse_bergstrasse_urls(regions["hesse_bergstrasse"], logger))
    return sorted(set(urls))


# Resumable download stage
def _url_filename(url: str) -> str:
    """Extract the decoded filename from a URL path."""
    filename = Path(unquote(urlparse(url).path)).name
    if not filename:
        raise ValueError(f"LoD2 URL has no filename: {url}")
    return filename


def _local_file_for_url(url: str, directory: Path) -> Path:
    """Find the downloaded file using decoded or original URL filename encoding."""
    decoded = directory / _url_filename(url)
    if decoded.is_file():
        return decoded
    raw_name = Path(urlparse(url).path).name
    raw = directory / raw_name
    return raw if raw.is_file() else decoded


def _write_url_list(path: Path, urls: list[str]) -> None:
    """Write aria2 input URLs atomically, rejecting line-breaking characters."""
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for url in urls:
            if "\n" in url or "\r" in url:
                raise ValueError("LoD2 URL contains a newline")
            stream.write(url + "\n")
    os.replace(temporary, path)


def _download(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Download selected files and record complete, missing, and partial transfers."""
    logger = infdb.get_worker_logger()
    signature = _selection_signature(cfg)
    signature_hash = _fingerprint(signature)

    # Reuse the URL list only when the region/scope fingerprint still matches.
    urls: list[str] = []
    if cfg["url_manifest"].is_file():
        saved = _read_json(cfg["url_manifest"])
        if saved.get("fingerprint") == signature_hash:
            urls = list(saved.get("urls") or [])

    if not urls:
        urls = _resolve_urls(infdb, cfg)
        if not urls:
            raise RuntimeError("LoD2: no URLs resolved for any active region")
        _write_json(
            cfg["url_manifest"],
            {"fingerprint": signature_hash, "selection": signature, "urls": urls},
        )

    names = [_url_filename(url) for url in urls]
    if len(names) != len(set(names)):
        raise RuntimeError(
            "LoD2 URL selection contains colliding destination filenames"
        )

    _write_url_list(cfg["aria2_urls"], urls)
    rc = utils.do_cmd(
        infdb,
        [
            "aria2c", "-c", "--allow-overwrite=false",
            "--auto-file-renaming=false", "--auto-save-interval=5",
            "--summary-interval=60", "--console-log-level=warn",
            "--max-file-not-found=0", "-x", "8", "-s", "8",
            "-d", str(cfg["gml_path"]), "-i", str(cfg["aria2_urls"]),
        ],
    )
    # aria2 codes 3 and 4 indicate unavailable resources, tolerated for
    # boundary tiles; other nonzero codes indicate a failed download stage.
    if rc not in (0, 3, 4):
        raise RuntimeError(f"LoD2 aria2 download failed with return code {rc}")

    complete: list[dict[str, str]] = []
    missing: list[str] = []
    partial: list[str] = []
    for url in urls:
        local = _local_file_for_url(url, cfg["gml_path"])
        control = Path(str(local) + ".aria2")
        if local.is_file() and local.stat().st_size > 0 and not control.exists():
            complete.append({"url": url, "path": str(local)})
        elif control.exists():
            partial.append(str(local))
        else:
            missing.append(url)

    if partial:
        raise RuntimeError(
            f"LoD2 download left {len(partial)} resumable transfer(s); "
            f"first: {partial[0]}"
        )
    if not complete:
        raise RuntimeError("LoD2 download produced no complete files")

    _write_json(
        cfg["download_manifest"],
        {"complete": complete, "missing_urls": missing},
    )
    logger.info(
        "LoD2: %d downloads complete; %d unavailable URLs skipped.",
        len(complete),
        len(missing),
    )


# ZIP extraction / modify stage
def _extract_gml_members(archive: Path, output_root: Path, logger) -> list[Path]:
    """Extract GML members, checking basenames and publishing complete files only."""
    archive_dir = output_root / archive.stem
    archive_dir.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []

    try:
        with ZipFile(archive, "r") as zip_file:
            members = [
                member for member in zip_file.infolist()
                if not member.is_dir() and member.filename.lower().endswith(".gml")
            ]
            if not members:
                raise RuntimeError(f"LoD2 ZIP contains no GML files: {archive}")

            # Flattened extraction must not overwrite two members with the same name.
            names = [Path(member.filename).name for member in members]
            if len(names) != len(set(names)):
                raise RuntimeError(
                    f"LoD2 ZIP contains colliding GML basenames: {archive}"
                )

            for member, name in zip(members, names):
                destination = archive_dir / name
                if destination.is_file() and destination.stat().st_size == member.file_size:
                    extracted.append(destination)
                    continue

                # Write to a temporary path and rename only after size validation.
                temporary = destination.with_suffix(destination.suffix + ".partial")
                temporary.unlink(missing_ok=True)
                try:
                    with zip_file.open(member) as source, temporary.open("wb") as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
                    if temporary.stat().st_size != member.file_size:
                        raise IOError(
                            f"Extracted size mismatch for {member.filename} in {archive}"
                        )
                    os.replace(temporary, destination)
                except Exception:
                    temporary.unlink(missing_ok=True)
                    raise
                extracted.append(destination)
    except BadZipFile as err:
        raise RuntimeError(f"LoD2 invalid ZIP file: {archive}") from err

    logger.debug("LoD2: extracted %d GML files from %s.", len(extracted), archive)
    return extracted


def _modify(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Collect direct GML downloads and extract GML files from ZIP archives."""
    logger = infdb.get_worker_logger()
    downloaded = _read_json(cfg["download_manifest"])
    gml_files: list[Path] = []

    for item in downloaded.get("complete", []):
        source = Path(item["path"])
        if not source.is_file() or source.stat().st_size == 0:
            raise FileNotFoundError(f"LoD2 downloaded file is missing: {source}")
        suffix = source.suffix.lower()
        if suffix == ".gml":
            gml_files.append(source)
        elif suffix == ".zip":
            gml_files.extend(_extract_gml_members(source, cfg["extract_path"], logger))
        else:
            raise RuntimeError(f"LoD2 unsupported downloaded file type: {source}")

    unique = sorted(set(gml_files))
    if not unique:
        raise RuntimeError("LoD2 modify stage produced no CityGML files")
    _write_json(
        cfg["gml_manifest"],
        {
            "download_manifest_fingerprint": _fingerprint(downloaded),
            "gml_files": [
                {"path": str(path), "size": path.stat().st_size} for path in unique
            ],
        },
    )


def _cleanup_modify(cfg: dict[str, Any]) -> None:
    cfg["gml_manifest"].unlink(missing_ok=True)
    if cfg["extract_path"].exists():
        _remove_owned_tree(cfg["extract_path"])
    cfg["extract_path"].mkdir(parents=True, exist_ok=True)


# 3DCityDB import
def _citydb_environment(infdb: InfDB) -> dict[str, str]:
    """Provide database credentials to the CityDB CLI through its environment."""
    params = infdb.get_db_parameters_dict()
    environment = os.environ.copy()
    environment.update(
        {
            "CITYDB_HOST": str(params["host"]),
            "CITYDB_PORT": str(params["exposed_port"]),
            "CITYDB_NAME": str(params["db"]),
            "CITYDB_USERNAME": str(params["user"]),
            "CITYDB_PASSWORD": str(params["password"]),
        }
    )
    return environment


def _citydb_connection_args(infdb: InfDB) -> list[str]:
    """Return non-secret CityDB CLI connection arguments."""
    params = infdb.get_db_parameters_dict()
    return [
        "-H", str(params["host"]),
        "-P", str(params["exposed_port"]),
        "-d", str(params["db"]),
        "-S", CITYDB_SCHEMA,
        "-u", str(params["user"]),
    ]


def _chunk_list(items: list[str], chunk_size: int) -> list[list[str]]:
    """Split file paths into bounded batches for parallel import."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be greater than zero")
    return [items[index : index + chunk_size] for index in range(0, len(items), chunk_size)]


def _import_lod2_batch(
    batch_files: list[str],
    tool_name: str,
    import_mode: str,
    batch_index: int,
    total_batches: int,
) -> bool:
    """Import one CityGML batch in a worker process."""
    process = mp.current_process()
    original_name = process.name
    process.name = f"LoD2-Import"

    infdb = None

    try:
        infdb = InfDB(tool_name=tool_name, config_path=CONFIG_PATH)
        logger = infdb.get_worker_logger()

        logger.info(
            "LoD2 batch %d/%d: importing %d files.",
            batch_index,
            total_batches,
            len(batch_files),
        )

        rc = utils.do_cmd(
            infdb,
            [
                "citydb", "import", "citygml",
                *_citydb_connection_args(infdb),
                f"--import-mode={import_mode}",
                *batch_files,
            ],
            env=_citydb_environment(infdb),
        )

        if rc != 0:
            logger.error(
                "LoD2 batch %d/%d failed with return code %d.",
                batch_index,
                total_batches,
                rc,
            )
            return False

        return True

    except Exception:
        if infdb is not None:
            infdb.get_worker_logger().exception(
                "LoD2 batch %d/%d failed unexpectedly.",
                batch_index,
                total_batches,
            )
        else:
            import logging

            logging.getLogger(__name__).exception(
                "Could not initialize LoD2 batch %d/%d.",
                batch_index,
                total_batches,
            )

        return False

    finally:
        # Restore worker state and close its logger even when import fails.
        try:
            if infdb is not None:
                infdb.stop_logger()
        finally:
            process.name = original_name


def _import(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Validate the GML manifest and import its files in batches of 200."""
    if cfg["import_mode"] not in {"skip", "replace"}:
        raise ValueError(
            "LoD2 staged resume requires import-mode 'skip' or 'replace'; "
            f"got {cfg['import_mode']!r}"
        )
    manifest = _read_json(cfg["gml_manifest"])
    files: list[str] = []
    for item in manifest.get("gml_files", []):
        path = Path(item["path"])
        if not path.is_file() or path.stat().st_size != int(item["size"]):
            raise RuntimeError(f"LoD2 GML no longer matches its manifest: {path}")
        files.append(str(path))
    if not files:
        raise RuntimeError("LoD2 GML manifest contains no files")

    batches = _chunk_list(files, 200)
    processes = max(1, min(utils.get_number_processes(infdb), len(batches)))
    args = [
        (
            batch,
            infdb.get_toolname(),
            cfg["import_mode"],
            index + 1,
            len(batches),
        )
        for index, batch in enumerate(batches)
    ]
    with mp.Pool(processes=processes) as pool:
        results = pool.starmap(_import_lod2_batch, args)
    if not all(results):
        raise RuntimeError("LoD2: one or more CityDB import batches failed")


def _import_and_build(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Import LoD2 into CityDB, then create the derived building tables."""
    _import(infdb, cfg)

    infdb.get_worker_logger().info(
        "LoD2: creating building_view and building_surface..."
    )
    utils.create_building_tables(infdb=infdb)


def _delete_citydb_features(infdb: InfDB) -> None:
    """Delete all features from this project's dedicated 3DCityDB."""
    rc = utils.do_cmd(
        infdb,
        [
            "citydb", "delete", "--delete-mode=delete", "--commit=1000",
            *_citydb_connection_args(infdb),
        ],
        env=_citydb_environment(infdb),
    )
    if rc != 0:
        raise RuntimeError(f"LoD2 CityDB cleanup failed with return code {rc}")


def _clean_derived_database_outputs(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Drop derived building tables and their helper schema."""
    schema = cfg["output_schema"].replace('"', '""')
    table = cfg["table_name"].replace('"', '""')
    with infdb.connect() as db:
        db.execute_query(f'DROP TABLE IF EXISTS "{schema}"."{table}_view" CASCADE;')
        db.execute_query(f'DROP TABLE IF EXISTS "{schema}"."{table}_surface" CASCADE;')
        db.execute_query(f'DROP SCHEMA IF EXISTS "{HELPER_SCHEMA}" CASCADE;')


def _clean_all(infdb: InfDB, cfg: dict[str, Any], state: ImportState) -> None:
    """Remove CityDB features, derived outputs, local files, and saved state."""
    logger = infdb.get_worker_logger()
    logger.info("LoD2: cleaning CityDB features, derived tables, files, and state.")
    _clean_derived_database_outputs(infdb, cfg)
    _delete_citydb_features(infdb)
    state.reset(remove_file=True)

    # Avoid deleting an external download directory twice when paths are nested.
    lod2_resolved = cfg["lod2_path"].resolve()
    gml_resolved = cfg["gml_path"].resolve()
    if gml_resolved != lod2_resolved and lod2_resolved not in gml_resolved.parents:
        _remove_owned_tree(cfg["gml_path"])
    _remove_owned_tree(cfg["lod2_path"])
    logger.info("LoD2 cleanup completed.")


# State validation and entry point
def _repair_state(infdb: InfDB, cfg: dict[str, Any], state: ImportState) -> None:
    """Invalidate download or modify state when manifests/files no longer match."""
    if state.is_complete(ImportStage.DOWNLOAD):
        valid = cfg["download_manifest"].is_file() and cfg["url_manifest"].is_file()
        if valid:
            url_manifest = _read_json(cfg["url_manifest"])
            valid = url_manifest.get("fingerprint") == _fingerprint(
                _selection_signature(cfg)
            )
        if valid:
            download_manifest = _read_json(cfg["download_manifest"])
            complete = download_manifest.get("complete", [])
            valid = bool(complete)
            for item in complete:
                path = Path(item["path"])
                if not path.is_file() or path.stat().st_size == 0:
                    valid = False
                    break
        if not valid:
            _invalidate_from(
                state,
                ImportStage.DOWNLOAD,
                infdb,
                "selection changed or download manifests are missing",
            )

    if state.is_complete(ImportStage.MODIFY):
        valid = cfg["gml_manifest"].is_file()
        if valid:
            manifest = _read_json(cfg["gml_manifest"])
            gml_files = manifest.get("gml_files", [])
            valid = bool(gml_files)
            for item in gml_files:
                path = Path(item["path"])
                if not path.is_file() or path.stat().st_size != int(item["size"]):
                    valid = False
                    break
        if not valid:
            _invalidate_from(
                state,
                ImportStage.MODIFY,
                infdb,
                "extracted GML files or manifest are missing",
            )


def load(infdb: InfDB) -> bool:
    """Run LoD2 through SETUP, DOWNLOAD, MODIFY, and IMPORT stages.

    Modes are RESUME (default), OVERWRITE, and CLEAN. Downloads and extraction
    are resumable. CityDB import uses ``skip`` or ``replace`` to support replay.
    """
    logger = infdb.get_worker_logger()
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    try:
        cfg = _get_config(infdb)
        cfg["lod2_path"].mkdir(parents=True, exist_ok=True)
        options = utils.get_import_options(infdb, LOADER_NAME)
        state = ImportState(path=cfg["state_file"], loader=LOADER_NAME)
        logger.info("Starting LoD2 loader with mode '%s'.", options.mode)

        if options.mode == ImportMode.CLEAN:
            _clean_all(infdb, cfg, state)
            return True

        if options.mode == ImportMode.OVERWRITE:
            _clean_all(infdb, cfg, state)
            cfg["lod2_path"].mkdir(parents=True, exist_ok=True)
            state = ImportState(path=cfg["state_file"], loader=LOADER_NAME)
        else:
            _repair_state(infdb, cfg, state)

        # Execute each stage through the shared import-state machinery.
        utils.execute_stage(
            stage=ImportStage.SETUP,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _setup(cfg),
            resumable=False,
        )
        utils.execute_stage(
            stage=ImportStage.DOWNLOAD,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _download(infdb, cfg),
            resumable=True,
        )
        utils.execute_stage(
            stage=ImportStage.MODIFY,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _modify(infdb, cfg),
            cleanup_fn=lambda: _cleanup_modify(cfg),
            resumable=True,
        )
        utils.execute_stage(
            stage=ImportStage.IMPORT,
            state=state,
            options=options,
            infdb=infdb,
            fn=lambda: _import_and_build(infdb, cfg),
            resumable=True,
        )

        logger.info("LoD2 data loaded successfully.")
        return True
    except Exception as err:
        logger.exception("An error occurred while processing LoD2 data: %s", err)
        raise

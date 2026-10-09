"""Stateful loader for the OpenData Bavaria DGM1 and TN datasets."""

from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pyinfdb import InfDB
from sqlalchemy import literal, text

from . import utils
from .import_state import ImportMode, ImportStage, ImportState
from .lod2 import _build_urls_for_region


LOADER_NAME = "opendata_bavaria"
DGM1_NAME = "gelaendemodell_1m"
TN_NAME = "tatsaechliche_nutzung"

# Restrict database identifiers to safe PostgreSQL-compatible names.
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# ---------------------------------------------------------------------------
# Generic lifecycle helpers
# ---------------------------------------------------------------------------

def _assert_identifier(value: str, label: str) -> str:
    """Validate a database identifier before interpolating it into SQL."""
    if not IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"Invalid PostgreSQL {label}: {value!r}")
    return value


def _write_json(path: Path, value: Any) -> None:
    """Atomically write a manifest to avoid leaving partial JSON files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, sort_keys=True)
    os.replace(temporary, path)


def _read_json(path: Path) -> Any:
    """Read a JSON manifest."""
    with path.open("r", encoding="utf-8") as stream:
        return json.load(stream)


def _fingerprint(value: Any) -> str:
    """Create a stable hash for detecting changes to configuration."""
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _run_dataset_lifecycle(
    infdb: InfDB,
    *,
    dataset_name: str,
    state_file: Path,
    setup_fn,
    download_fn,
    modify_fn,
    import_fn,
    clean_all_fn,
    download_resumable: bool,
) -> None:
    """Execute one dataset's setup, download, modification, and import stages."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    options = utils.get_import_options(infdb, LOADER_NAME)
    state = ImportState(path=state_file, loader=f"{LOADER_NAME}:{dataset_name}")

    logger = infdb.get_worker_logger()
    logger.info(
        "Starting %s/%s with mode '%s'.", LOADER_NAME, dataset_name, options.mode
    )

    # CLEAN removes the dataset's database and local artifacts.
    if options.mode == ImportMode.CLEAN:
        clean_all_fn(state)
        return

    # OVERWRITE cleans existing outputs and initializes fresh recovery state.
    if options.mode == ImportMode.OVERWRITE:
        clean_all_fn(state)
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state = ImportState(path=state_file, loader=f"{LOADER_NAME}:{dataset_name}")

    # Execute the shared lifecycle in dependency order.
    utils.execute_stage(
        stage=ImportStage.SETUP,
        state=state,
        options=options,
        infdb=infdb,
        fn=setup_fn,
        resumable=False,
    )
    utils.execute_stage(
        stage=ImportStage.DOWNLOAD,
        state=state,
        options=options,
        infdb=infdb,
        fn=download_fn,
        resumable=download_resumable,
    )
    utils.execute_stage(
        stage=ImportStage.MODIFY,
        state=state,
        options=options,
        infdb=infdb,
        fn=modify_fn,
        resumable=True,
    )
    utils.execute_stage(
        stage=ImportStage.IMPORT,
        state=state,
        options=options,
        infdb=infdb,
        fn=import_fn,
        resumable=False,
    )


# ---------------------------------------------------------------------------
# DGM1 helpers and stages
# ---------------------------------------------------------------------------

def _chunk_list(items: list[Any], batch_size: int) -> list[list[Any]]:
    """Split a sequence into batches of at most batch_size items."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    return [
        items[index : index + batch_size]
        for index in range(0, len(items), batch_size)
    ]


def _write_file_list(values: list[str | Path], list_path: Path) -> None:
    """Write paths or URLs in the line-oriented format expected by GDAL/aria2."""
    temporary = list_path.with_suffix(list_path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        for value in values:
            stream.write(f"{value}\n")
    os.replace(temporary, list_path)


def _convert_dgm1_tile_to_cog_worker(
    source_tif_str: str,
    output_tif_str: str,
    target_res: float | None = None,
) -> tuple[bool, str | None, str | None]:
    """Convert a source TIFF to a Cloud Optimized GeoTIFF (COG)."""
    source_tif = Path(source_tif_str)
    output_tif = Path(output_tif_str)
    temporary = output_tif.with_suffix(output_tif.suffix + ".partial")

    try:
        # Reuse an existing non-empty output to support recovery after interruption.
        if output_tif.is_file() and output_tif.stat().st_size > 0:
            return True, str(output_tif), None

        output_tif.parent.mkdir(parents=True, exist_ok=True)
        temporary.unlink(missing_ok=True)

        if target_res:
            # Warp to the requested resolution and average pixels when resampling.
            cmd = [
                "gdalwarp", "-overwrite", "-of", "COG",
                "-co", "COMPRESS=DEFLATE", "-co", "PREDICTOR=2",
                "-co", "BLOCKSIZE=512", "-r", "average",
                "-tr", str(target_res), str(target_res),
                "-srcnodata", "-9999", "-dstnodata", "-9999",
                str(source_tif), str(temporary),
            ]
        else:
            # Preserve the original resolution while creating a tiled COG.
            cmd = [
                "gdal_translate", "-of", "COG",
                "-co", "COMPRESS=DEFLATE", "-co", "PREDICTOR=2",
                "-co", "BLOCKSIZE=512", "-a_nodata", "-9999",
                str(source_tif), str(temporary),
            ]

        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        if proc.returncode != 0:
            raise RuntimeError(f"{cmd[0]} failed for {source_tif}: {proc.stdout}")
        if not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError(f"COG output is empty for {source_tif}")

        # Publish the completed output atomically, avoiding partial final files.
        os.replace(temporary, output_tif)
        return True, str(output_tif), None
    except Exception as err:
        temporary.unlink(missing_ok=True)
        return False, None, str(err)


def _convert_dgm1_batch_to_cogs(
    batch: list[str],
    cog_dir_str: str,
    batch_idx: int,
    total_batches: int,
    target_res: float | None = None,
) -> tuple[bool, list[str], list[str], int, int]:
    """Convert one batch of source tiles and collect successes and errors."""
    cog_paths: list[str] = []
    errors: list[str] = []
    cog_dir = Path(cog_dir_str)

    for source_tif_str in batch:
        source_tif = Path(source_tif_str)
        ok, cog_path, error = _convert_dgm1_tile_to_cog_worker(
            source_tif_str,
            str(cog_dir / source_tif.name),
            target_res,
        )
        if ok and cog_path:
            cog_paths.append(cog_path)
        else:
            errors.append(error or f"Unknown conversion error for {source_tif}")

    return not errors, cog_paths, errors, batch_idx, total_batches


def _convert_dgm1_batch_to_cogs_star(args):
    """Adapt a tuple of worker arguments for multiprocessing.Pool."""
    return _convert_dgm1_batch_to_cogs(*args)


def _convert_dgm1_tiles_to_cogs_in_parallel(
    infdb: InfDB,
    tile_paths: list[Path],
    cog_dir: Path,
    *,
    batch_size: int = 200,
    processes: int | None = None,
    target_res: float | None = None,
) -> list[Path]:
    """Convert tiles concurrently, failing the stage if any conversion fails."""
    logger = infdb.get_worker_logger()
    if not tile_paths:
        return []

    batches = _chunk_list([str(path) for path in tile_paths], batch_size)
    processes = processes or utils.get_number_processes(infdb)
    processes = max(1, min(processes, len(batches)))
    worker_args = [
        (batch, str(cog_dir), index + 1, len(batches), target_res)
        for index, batch in enumerate(batches)
    ]

    outputs: list[Path] = []
    errors: list[str] = []

    # Process batches concurrently; results may arrive out of submission order.
    with mp.Pool(processes=processes) as pool:
        for completed, result in enumerate(
            pool.imap_unordered(_convert_dgm1_batch_to_cogs_star, worker_args),
            start=1,
        ):
            ok, batch_paths, batch_errors, batch_idx, total = result
            logger.info(
                "DGM1 COG: completed %d/%d batches (batch %d produced %d files).",
                completed, total, batch_idx, len(batch_paths),
            )
            outputs.extend(Path(path) for path in batch_paths)
            if not ok:
                errors.extend(batch_errors)

    if errors:
        raise RuntimeError(
            f"DGM1 COG conversion failed for {len(errors)} tile(s); "
            f"first error: {errors[0]}"
        )
    return sorted(set(outputs))


def _build_consolidated_overview(
    infdb: InfDB, vrt_path: Path, output_path: Path
) -> Path:
    """Build a consolidated overview GeoTIFF and its pyramid."""
    temporary = output_path.with_suffix(output_path.suffix + ".partial")
    temporary.unlink(missing_ok=True)

    try:
        # Mosaic the scope-wide VRT into a compressed GeoTIFF.
        rc = utils.do_cmd(
            infdb,
            [
                "gdalwarp", "-overwrite", "-of", "GTiff",
                "-co", "TILED=YES", "-co", "COMPRESS=DEFLATE",
                "-co", "PREDICTOR=2", "-co", "BIGTIFF=YES",
                "-co", "NUM_THREADS=ALL_CPUS", "-srcnodata", "-9999",
                "-dstnodata", "-9999", "-multi", "-wo",
                "NUM_THREADS=ALL_CPUS", str(vrt_path), str(temporary),
            ],
        )
        if rc != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError("DGM1 consolidated overview generation failed")

        # Build progressively coarser levels for faster map rendering.
        rc = utils.do_cmd(
            infdb,
            [
                "gdaladdo", "-r", "average", str(temporary),
                "2", "4", "8", "16", "32", "64", "128", "256", "512",
            ],
        )
        if rc != 0:
            raise RuntimeError("DGM1 overview pyramid generation failed")

        os.replace(temporary, output_path)
        return output_path
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _dgm1_config(infdb: InfDB, base_path: Path) -> dict[str, Any]:
    """Build paths and settings for the DGM1 raster dataset."""
    root = [infdb.get_toolname(), "sources", LOADER_NAME]
    path = root + ["datasets", DGM1_NAME]
    configured_res = infdb.get_config_value(path + ["target_resolution"])
    target_res = float(configured_res) if configured_res else None

    # A 1 m target matches the source resolution, so no warp is needed.
    if target_res == 1.0:
        target_res = None

    work_dir = base_path / DGM1_NAME
    cog_dir = work_dir / (f"cogs_{target_res:g}m" if target_res else "cogs")
    return {
        "name": DGM1_NAME,
        "schema": str(infdb.get_config_value(root + ["schema"])),
        "table": str(infdb.get_config_value(path + ["table_name"])),
        "source_srid": int(infdb.get_config_value(path + ["srid"])),
        "target_res": target_res,
        "region": {
            "status": infdb.get_config_value(path + ["status"]),
            "state_prefix": infdb.get_config_value(path + ["state_prefix"]),
            "base_url": infdb.get_config_value(path + ["base_url"]),
            "tile_size_m": infdb.get_config_value(path + ["tile_size_m"]),
            "filename_template": infdb.get_config_value(path + ["filename_template"]),
        },
        "work_dir": work_dir,
        "cog_dir": cog_dir,
        "state_file": work_dir / "import_state.json",
        "url_manifest": work_dir / "dgm1_urls.json",
        "download_manifest": work_dir / "dgm1_downloads.json",
        "cog_manifest": work_dir / "dgm1_cogs.json",
        "url_list": work_dir / "dgm1_aria2_urls.txt",
        "file_list": work_dir / "dgm1_scope_cog_files.txt",
        "vrt": work_dir / "dgm1_scope_cogs.vrt",
        "overview": work_dir / f"dgm1_overview_{target_res or 1:g}m.tif",
    }


def _setup_dgm1(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Prepare DGM1 directories and enable PostGIS raster support."""
    cfg["work_dir"].mkdir(parents=True, exist_ok=True)
    cfg["cog_dir"].mkdir(parents=True, exist_ok=True)
    with infdb.connect() as db:
        db.execute_query(
            "CREATE EXTENSION IF NOT EXISTS postgis_raster SCHEMA public CASCADE;"
        )


def _download_dgm1(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Resolve regional tile URLs and download all available tiles with aria2."""
    logger = infdb.get_worker_logger()
    current_fingerprint = _fingerprint(cfg["region"])
    urls: list[str]

    # Reuse the URL manifest only when its region configuration still matches.
    if cfg["url_manifest"].is_file():
        saved = _read_json(cfg["url_manifest"])
        if saved.get("config_fingerprint") == current_fingerprint:
            urls = saved["urls"]
        else:
            urls = []
    else:
        urls = []

    if not urls:
        urls = sorted(
            set(_build_urls_for_region("DGM1 Bavaria", cfg["region"], infdb, logger))
        )
        if not urls:
            raise RuntimeError("No DGM1 URLs resolved for the active scope")
        _write_json(
            cfg["url_manifest"],
            {"config_fingerprint": current_fingerprint, "urls": urls},
        )

    # Ensure every URL maps to a unique local filename.
    filenames = [Path(urlparse(url).path).name for url in urls]
    if any(not filename for filename in filenames):
        raise ValueError("A DGM1 URL has no filename")
    if len(filenames) != len(set(filenames)):
        raise ValueError("DGM1 URLs contain duplicate destination filenames")

    _write_file_list(urls, cfg["url_list"])

    # -c resumes partial transfers; disabled auto-renaming keeps paths predictable.
    cmd = [
        "aria2c", "-c", "--allow-overwrite=false", "--auto-file-renaming=false",
        "--auto-save-interval=5", "--summary-interval=60",
        "--console-log-level=warn", "--max-file-not-found=1",
        "-x", "8", "-s", "8", "-d", str(cfg["work_dir"]),
        "-i", str(cfg["url_list"]),
    ]
    rc = utils.do_cmd(infdb, cmd)

    # Missing-resource return codes are tolerated because some boundary tiles
    # may not exist. Other aria2 errors remain fatal.
    if rc not in (0, 3, 4):
        raise RuntimeError(f"DGM1 aria2 download failed with return code {rc}")

    complete: list[str] = []
    missing: list[str] = []
    partial: list[str] = []

    # Classify results using both file presence and aria2's control files.
    for url, filename in zip(urls, filenames):
        target = cfg["work_dir"] / filename
        control = Path(str(target) + ".aria2")
        if target.is_file() and target.stat().st_size > 0 and not control.exists():
            complete.append(str(target))
        elif control.exists():
            partial.append(str(target))
        else:
            missing.append(url)

    if partial:
        raise RuntimeError(
            f"DGM1 download left {len(partial)} resumable transfer(s); "
            f"first: {partial[0]}"
        )
    if not complete:
        raise RuntimeError("DGM1 download produced no complete TIFF files")

    # Record successful tiles and unavailable boundary URLs for later stages.
    _write_json(
        cfg["download_manifest"],
        {"urls": urls, "complete_files": complete, "missing_urls": missing},
    )
    logger.info(
        "DGM1 download selected %d complete tiles; "
        "%d boundary URLs were unavailable.",
        len(complete), len(missing),
    )


def _modify_dgm1(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Convert downloaded tiles to COGs and build the scope-wide VRT."""
    manifest = _read_json(cfg["download_manifest"])
    tile_paths = [Path(path) for path in manifest["complete_files"]]

    # Verify manifest paths before starting potentially expensive conversion.
    invalid = [
        path for path in tile_paths
        if not path.is_file() or path.stat().st_size == 0
    ]
    if invalid:
        raise FileNotFoundError(f"DGM1 source tile is missing: {invalid[0]}")

    cog_paths = _convert_dgm1_tiles_to_cogs_in_parallel(
        infdb,
        tile_paths,
        cfg["cog_dir"],
        processes=utils.get_number_processes(infdb),
        target_res=cfg["target_res"],
    )
    if not cog_paths:
        raise RuntimeError("DGM1 COG conversion produced no files")

    _write_file_list(cog_paths, cfg["file_list"])

    # Build the virtual mosaic from the converted COGs.
    temporary_vrt = cfg["vrt"].with_suffix(".vrt.partial")
    temporary_vrt.unlink(missing_ok=True)
    rc = utils.do_cmd(
        infdb,
        [
            "gdalbuildvrt", "-overwrite", "-srcnodata", "-9999",
            "-vrtnodata", "-9999", "-input_file_list", str(cfg["file_list"]),
            str(temporary_vrt),
        ],
    )
    if rc != 0 or not temporary_vrt.is_file() or temporary_vrt.stat().st_size == 0:
        temporary_vrt.unlink(missing_ok=True)
        raise RuntimeError("DGM1 failed to build its scope VRT")
    os.replace(temporary_vrt, cfg["vrt"])

    overview: str | None = None
    try:
        # The overview is optional; failure does not block the main raster import.
        overview = str(
            _build_consolidated_overview(infdb, cfg["vrt"], cfg["overview"])
        )
    except Exception as err:
        infdb.get_worker_logger().warning(
            "DGM1 consolidated overview could not be built: %s", err
        )

    # Store paths to the verified inputs and generated outputs for IMPORT.
    _write_json(
        cfg["cog_manifest"],
        {
            "source_files": [str(path) for path in tile_paths],
            "cog_files": [str(path) for path in cog_paths],
            "vrt": str(cfg["vrt"]),
            "overview": overview,
        },
    )


def _clean_dgm1_database(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Drop the DGM1 raster table and its known overview tables."""
    schema = _assert_identifier(cfg["schema"], "schema")
    table = _assert_identifier(cfg["table"], "table")

    with infdb.connect() as db:
        db.execute_query(f'DROP TABLE IF EXISTS "{schema}"."{table}" CASCADE;')

        # Remove overview tables associated with the supported scale factors.
        for factor in (4, 8, 16):
            db.execute_query(
                f'DROP TABLE IF EXISTS "{schema}"."o_{factor}_{table}" CASCADE;'
            )


def _import_dgm1(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Register COG rasters in PostGIS and create spatial constraints and indexes."""
    logger = infdb.get_worker_logger()
    schema = _assert_identifier(cfg["schema"], "schema")
    table = _assert_identifier(cfg["table"], "table")
    manifest = _read_json(cfg["cog_manifest"])
    cog_paths = [Path(path) for path in manifest["cog_files"]]

    # Fail before modifying the database if any required COG is missing.
    invalid = [
        path for path in cog_paths
        if not path.is_file() or path.stat().st_size == 0
    ]
    if invalid:
        raise FileNotFoundError(f"DGM1 COG is missing: {invalid[0]}")

    _clean_dgm1_database(infdb, cfg)
    target = f"{schema}.{table}"

    # Supply the database password through the environment rather than
    # embedding it in the psql command string.
    db_params = infdb.get_db_parameters_dict()
    db_env = os.environ.copy()
    db_env["PGPASSWORD"] = str(db_params["password"])

    psql = " ".join(
        [
            "psql", "--no-psqlrc", "-q", "-v", "ON_ERROR_STOP=1", "-X",
            "-h", shlex.quote(str(db_params["host"])),
            "-p", shlex.quote(str(db_params["exposed_port"])),
            "-U", shlex.quote(str(db_params["user"])),
            "-d", shlex.quote(str(db_params["db"])),
        ]
    )

    # Limit each raster2pgsql invocation to 500 files to avoid oversized commands.
    chunks = _chunk_list(cog_paths, 500)

    for index, chunk in enumerate(chunks, start=1):
        paths = " ".join(shlex.quote(str(path)) for path in chunk)

        # Create the table on the first chunk, then append subsequent chunks.
        append = "" if index == 1 else "-a "
        pipeline = (
            f"raster2pgsql -q -s {cfg['source_srid']} -R -F {append}"
            f"-t auto -N -9999 {paths} {shlex.quote(target)} | {psql}"
        )
        if utils.do_cmd(infdb, pipeline, shell=True, env=db_env) != 0:
            raise RuntimeError(
                f"DGM1 registration failed for chunk {index}/{len(chunks)}"
            )

        if index % 10 == 0 or index == len(chunks):
            logger.info("DGM1 registered %d/%d chunks.", index, len(chunks))

    # Add raster constraints, a spatial index, and planner statistics.
    with infdb.connect() as db:
        db.execute_query(
            f"SELECT AddRasterConstraints('{schema}'::name, '{table}'::name, 'rast'::name);"
        )
        db.execute_query(
            f'CREATE INDEX IF NOT EXISTS "{table}_rast_gix" '
            f'ON "{schema}"."{table}" USING GIST (ST_ConvexHull(rast));'
        )
        db.execute_query(f'ANALYZE "{schema}"."{table}";')

        # Execute a summary query to count raster rows and valid pixels.
        db.execute_query(
            f'SELECT COUNT(*), SUM(ST_Count(rast, 1, TRUE)) FROM "{schema}"."{table}";'
        )


def _clean_all_dgm1(
    infdb: InfDB, cfg: dict[str, Any], state: ImportState
) -> None:
    """Remove DGM1 database outputs and all local processing artifacts."""
    logger = infdb.get_worker_logger()
    logger.info("Cleaning all DGM1 database and local outputs.")
    _clean_dgm1_database(infdb, cfg)
    state.reset(remove_file=True)

    if cfg["work_dir"].exists():
        shutil.rmtree(cfg["work_dir"])


# ---------------------------------------------------------------------------
# TN helpers and stages
# ---------------------------------------------------------------------------

def _get_gpkg_layers(gpkg: Path) -> list[str]:
    """Discover GeoPackage layers, preferring ogrinfo's JSON output."""
    try:
        output = subprocess.check_output(
            ["ogrinfo", "-ro", "-q", "-json", str(gpkg)], text=True
        )
        data = json.loads(output)
        return [
            layer["name"]
            for layer in data.get("layers", [])
            if layer.get("name")
        ]
    except Exception:
        # Fall back to parsing the traditional ogrinfo text listing.
        output = subprocess.check_output(
            ["ogrinfo", "-ro", "-q", str(gpkg)],
            text=True,
            stderr=subprocess.STDOUT,
        )
        return [
            line.split(":", 1)[1].split("(", 1)[0].strip()
            for line in output.splitlines()
            if ":" in line and "(" in line
        ]


def _tn_config(infdb: InfDB, base_path: Path) -> dict[str, Any]:
    """Build paths and settings for the Tatsächliche Nutzung dataset."""
    root = [infdb.get_toolname(), "sources", LOADER_NAME]
    path = root + ["datasets", TN_NAME]
    work_dir = base_path / TN_NAME
    url = str(infdb.get_config_value(path + ["url"]))

    # Use the URL's filename, with a fallback for URLs without a path filename.
    filename = Path(urlparse(url).path).name or "Nutzung_kreis.gpkg"
    dataset_cfg = infdb.get_config_value(root + ["datasets"]) or {}
    raw = dataset_cfg.get(TN_NAME, {})

    return {
        "name": TN_NAME,
        "schema": str(raw.get("schema") or infdb.get_config_value(root + ["schema"])),
        "table": str(infdb.get_config_value(path + ["table_name"])),
        "url": url,
        "work_dir": work_dir,
        "gpkg": work_dir / filename,
        "state_file": work_dir / "import_state.json",
        "layer_manifest": work_dir / "tn_layers.json",
    }


def _setup_tn(cfg: dict[str, Any]) -> None:
    """Create the TN working directory."""
    cfg["work_dir"].mkdir(parents=True, exist_ok=True)


def _download_tn(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Download the TN GeoPackage and validate the returned file path."""
    downloaded = utils.download_files(cfg["url"], str(cfg["work_dir"]), infdb)
    if not downloaded:
        raise RuntimeError("TN downloader returned no file")

    actual = Path(downloaded[0])
    if actual != cfg["gpkg"]:
        raise RuntimeError(f"TN downloader returned unexpected path: {actual}")
    if not actual.is_file() or actual.stat().st_size == 0:
        raise RuntimeError(f"TN GeoPackage is missing or empty: {actual}")


def _modify_tn(cfg: dict[str, Any]) -> None:
    """Discover TN layers and save a manifest tied to the downloaded file size."""
    layers = _get_gpkg_layers(cfg["gpkg"])
    if not layers:
        raise RuntimeError(f"TN GeoPackage contains no layers: {cfg['gpkg']}")

    _write_json(
        cfg["layer_manifest"],
        {
            "gpkg": str(cfg["gpkg"]),
            "size": cfg["gpkg"].stat().st_size,
            "layers": layers,
        },
    )


def _clean_tn_database(infdb: InfDB, cfg: dict[str, Any]) -> None:
    """Remove the TN target table and dependent database objects."""
    utils.clean_target(
        infdb,
        schema=_assert_identifier(cfg["schema"], "schema"),
        target=_assert_identifier(cfg["table"], "table"),
        target_type="table",
        cascade=True,
    )


def _normalise_view_suffix(value: str) -> str:
    """Normalize a land-use category into a view-name suffix."""
    substitutions = {
        "und ": "", " ": "_", "-": "", "/": "_",
        "Ã¤": "ae", "Ã¶": "oe", "Ã¼": "ue", "ÃŸ": "ss", ",": "",
        "Ã„": "Ae", "Ã–": "Oe", "Ãœ": "Ue",
    }
    result = value
    for old, new in substitutions.items():
        result = result.replace(old, new)

    # Remove unsupported characters and provide a fallback for empty results.
    result = re.sub(r"[^A-Za-z0-9_]", "", result).strip("_").lower()
    return result or "unbekannt"


def _tn_view_name(table: str, nutzart: str, used: set[str]) -> str:
    """Create a unique, PostgreSQL-length-safe view name for a land-use category."""
    base = f"{table}_{_normalise_view_suffix(nutzart)}"
    candidate = base[:63]

    # Add a stable hash when truncation could cause collisions or the name is too long.
    if candidate in used or len(base) > 63:
        digest = hashlib.sha1(nutzart.encode("utf-8")).hexdigest()[:8]
        candidate = f"{base[:54]}_{digest}"

    if candidate in used:
        raise RuntimeError(f"TN view-name collision for {nutzart!r}")

    used.add(candidate)
    return candidate


def _import_tn(infdb: InfDB, cfg: dict[str, Any], target_epsg: int) -> None:
    """Import TN features and create category-specific views."""
    logger = infdb.get_worker_logger()
    schema = _assert_identifier(cfg["schema"], "schema")
    table = _assert_identifier(cfg["table"], "table")
    manifest = _read_json(cfg["layer_manifest"])
    layers = manifest["layers"]

    # Ensure the downloaded file has not changed since layer discovery.
    if not cfg["gpkg"].is_file() or cfg["gpkg"].stat().st_size != manifest["size"]:
        raise RuntimeError("TN GeoPackage no longer matches its layer manifest")

    # Obtain the configured geographic scope in the target coordinate system.
    clip_wkt, _, _ = utils.get_clip_geometry(
        target_crs=target_epsg,
        infdb=infdb,
        state_prefix="09",
    )
    if not clip_wkt:
        raise RuntimeError("TN scope geometry is unavailable")

    _clean_tn_database(infdb, cfg)
    with infdb.connect() as db:
        db.execute_query(f'CREATE SCHEMA IF NOT EXISTS "{schema}";')

    # Import the discovered layers into the same target table using scoped import.
    utils.import_layers(
        input_file=str(cfg["gpkg"]),
        layers=layers,
        schema=schema,
        infdb=infdb,
        layer_names=[table] * len(layers),
        scope=True,
        overwrite=True,
    )

    engine = infdb.get_db_engine()
    with engine.begin() as connection:
        # Build one view per distinct non-null land-use category.
        nutzarten = connection.execute(
            text(
                f'SELECT DISTINCT nutzart FROM "{schema}"."{table}" '
                "WHERE nutzart IS NOT NULL"
            )
        ).scalars().all()

        used: set[str] = set()
        for nutzart in nutzarten:
            nutzart = str(nutzart)
            view = _tn_view_name(table, nutzart, used)

            # Compile the value as a SQL literal because bind parameters
            # cannot be used directly in a stored view definition.
            literal_value = str(
                literal(nutzart).compile(
                    dialect=connection.dialect,
                    compile_kwargs={"literal_binds": True},
                )
            )
            connection.exec_driver_sql(
                f'CREATE OR REPLACE VIEW "{schema}"."{view}" AS '
                f'SELECT * FROM "{schema}"."{table}" WHERE nutzart = {literal_value}'
            )

        # Validate that features were imported and create a spatial index.
        total = connection.execute(
            text(f'SELECT COUNT(*) FROM "{schema}"."{table}"')
        ).scalar_one()
        if total <= 0:
            raise RuntimeError(f"TN imported no rows into {schema}.{table}")

        connection.exec_driver_sql(
            f'CREATE INDEX IF NOT EXISTS "{table}_geom_gix" '
            f'ON "{schema}"."{table}" USING GIST (geom)'
        )

    logger.info("TN imported %s rows into %s.%s.", f"{total:,}", schema, table)


def _clean_all_tn(
    infdb: InfDB, cfg: dict[str, Any], state: ImportState
) -> None:
    """Remove TN database outputs and local recovery files."""
    logger = infdb.get_worker_logger()
    logger.info("Cleaning all TN database and local outputs.")
    _clean_tn_database(infdb, cfg)
    state.reset(remove_file=True)

    if cfg["work_dir"].exists():
        shutil.rmtree(cfg["work_dir"])


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def load(infdb: InfDB) -> bool:
    """Load active DGM1 and TN datasets using independent staged lifecycles.

    Each dataset has its own state file and manifests. Import modes are resolved
    through the shared import-options configuration.
    """
    logger = infdb.get_worker_logger()
    if not utils.if_active(LOADER_NAME, infdb):
        return True

    try:
        root = [infdb.get_toolname(), "sources", LOADER_NAME]
        base_path = Path(
            infdb.get_config_path(root + ["path", "base"], type="loader")
        )
        datasets = infdb.get_config_value(root + ["datasets"]) or {}
        target_epsg = int(infdb.get_db_parameters_dict()["epsg"])

        # Process DGM1 only when explicitly marked active.
        dgm1_raw = datasets.get(DGM1_NAME, {})
        if dgm1_raw.get("status") == "active":
            cfg = _dgm1_config(infdb, base_path)
            _run_dataset_lifecycle(
                infdb,
                dataset_name=DGM1_NAME,
                state_file=cfg["state_file"],
                setup_fn=lambda: _setup_dgm1(infdb, cfg),
                download_fn=lambda: _download_dgm1(infdb, cfg),
                modify_fn=lambda: _modify_dgm1(infdb, cfg),
                import_fn=lambda: _import_dgm1(infdb, cfg),
                clean_all_fn=lambda state: _clean_all_dgm1(infdb, cfg, state),
                download_resumable=True,
            )

        # Process Tatsächliche Nutzung independently when it is active.
        tn_raw = datasets.get(TN_NAME, {})
        if tn_raw.get("status") == "active":
            cfg = _tn_config(infdb, base_path)
            _run_dataset_lifecycle(
                infdb,
                dataset_name=TN_NAME,
                state_file=cfg["state_file"],
                setup_fn=lambda: _setup_tn(cfg),
                download_fn=lambda: _download_tn(infdb, cfg),
                modify_fn=lambda: _modify_tn(cfg),
                import_fn=lambda: _import_tn(infdb, cfg, target_epsg),
                clean_all_fn=lambda state: _clean_all_tn(infdb, cfg, state),
                download_resumable=True,
            )

        logger.info("OpenData Bavaria data loaded successfully.")
        return True

    except Exception as err:
        # Preserve the traceback in the loader log and propagate the failure.
        logger.exception("An error occurred in OpenData Bavaria loader: %s", err)
        raise
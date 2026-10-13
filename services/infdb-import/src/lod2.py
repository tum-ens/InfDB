import multiprocessing as mp
import os
import sys
from datetime import datetime
from zipfile import BadZipFile, ZipFile

from pyinfdb import InfDB
from shapely import wkt as shapely_wkt
from shapely.geometry import box

from . import utils


def _urls_to_local_citygml_paths(urls: list[str], gml_path: str, log, missing_urls=()) -> list[str]:
    """Resolve current-run URLs to existing local CityGML file paths.

    Supports:
    - direct .gml files
    - .zip files containing .gml files

    Important:
    This function only resolves files belonging to the current URL list.
    It does not import every file in the shared CityGML folder.
    Every expected URL must resolve to GML files, otherwise the import fails.
    """
    local_files = []
    unresolved_files = []

    for url, filename in utils._aria2_targets(urls):
        if url in missing_urls:
            continue
        local_path = os.path.join(gml_path, filename)

        if not os.path.isfile(local_path):
            unresolved_files.append(local_path)
            continue

        if filename.lower().endswith(".gml"):
            local_files.append(local_path)
            continue

        if filename.lower().endswith(".zip"):
            try:
                with ZipFile(local_path, "r") as zf:
                    gml_members = [member for member in zf.namelist() if member.lower().endswith(".gml")]

                    if not gml_members:
                        raise RuntimeError(f"LoD2 ZIP contains no GML files: {local_path}")

                    for member in gml_members:
                        extracted_filename = os.path.basename(member)

                        if not extracted_filename:
                            continue

                        extracted_path = os.path.join(gml_path, extracted_filename)

                        # Existing members may belong to an older downloaded ZIP.
                        with zf.open(member) as src, open(extracted_path, "wb") as dst:
                            dst.write(src.read())

                        local_files.append(extracted_path)

            except BadZipFile:
                log.exception("LoD2 invalid ZIP file: %s", local_path)
                raise

            continue

        log.warning("LoD2 unsupported file type: %s", local_path)
        unresolved_files.append(local_path)

    if unresolved_files:
        log.warning("LoD2: %d expected files could not be resolved after download.", len(unresolved_files))
        for path in unresolved_files[:20]:
            log.warning("Unresolved file: %s", path)
        if len(unresolved_files) > 20:
            log.warning("... and %d more unresolved files.", len(unresolved_files) - 20)
        raise RuntimeError("LoD2: expected downloads are missing or contain no usable GML files")

    return sorted(set(local_files))


def _redownload_invalid_gml_tiles(
    infdb: InfDB,
    urls: list[str],
    gml_path: str,
    log,
    max_retries: int = 3,
) -> None:
    """Validate downloaded/cached .gml tiles and re-download malformed ones.

    Existing files are reused by aria2c, so a corrupted tile would otherwise
    never be repaired. Invalid files are deleted and fetched again one by one
    without segmentation. Raises if a tile is still invalid after max_retries.
    """
    gml_tiles = {}
    for url in urls:
        filename = utils._aria2_targets([url])[0][1]
        local_path = os.path.join(gml_path, filename)
        if filename.lower().endswith(".gml") and os.path.isfile(local_path):
            gml_tiles[local_path] = url

    if not gml_tiles:
        return

    paths = list(gml_tiles)
    processes = max(1, min(utils.get_number_processes(infdb), len(paths)))
    with mp.Pool(processes=processes) as pool:
        valid = pool.map(utils.is_well_formed_xml, paths)
    invalid = [path for path, ok in zip(paths, valid, strict=True) if not ok]

    log.info("LoD2: validated %d GML tiles, %d malformed.", len(paths), len(invalid))

    still_invalid = []
    for path in invalid:
        for attempt in range(1, max_retries + 1):
            log.warning("LoD2: malformed GML %s, re-downloading (attempt %d/%d).", path, attempt, max_retries)
            for stale in (path, path + ".aria2"):
                if os.path.exists(stale):
                    os.remove(stale)
            utils.download_aria2c(
                infdb,
                gml_tiles[path],
                output_dir=gml_path,
                output_filename=os.path.basename(path),
                connections=1,
                max_connection_per_server=1,
                continue_download=False,
            )
            if utils.is_well_formed_xml(path):
                break
        else:
            still_invalid.append(path)

    if still_invalid:
        for path in still_invalid:
            log.error("LoD2: GML still malformed after %d re-downloads: %s", max_retries, path)
        raise RuntimeError(f"LoD2: {len(still_invalid)} GML tiles are malformed after re-download")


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
) -> bool:
    """Import one batch of GML files directly with citydb."""
    try:
        infdb = InfDB(tool_name=tool_name, config_path="../configs/config-infdb-import.yml")
        log = infdb.get_worker_logger()

        if not batch_files:
            log.info("LoD2 batch %d/%d: empty batch, skipping.", batch_index, total_batches)
            return True

        source_cfg = [infdb.get_toolname(), "sources", "lod2"]
        params = infdb.get_db_parameters_dict()
        import_mode = infdb.get_config_value(source_cfg + ["import-mode"]) or "skip"

        log.info(
            "LoD2 batch %d/%d: importing %d files.",
            batch_index,
            total_batches,
            len(batch_files),
        )

        cmd_parts = [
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
            f"--import-mode={import_mode}",
            *batch_files,
        ]

        return_code = utils.do_cmd(infdb, cmd_parts)

        if return_code != 0:
            log.error(
                "LoD2 batch %d/%d failed with return code %d.",
                batch_index,
                total_batches,
                return_code,
            )
            return False

        log.info("LoD2 batch %d/%d imported successfully.", batch_index, total_batches)
        return True

    except Exception:
        if "log" in locals():
            log.exception("LoD2 batch %d/%d failed unexpectedly.", batch_index, total_batches)
        return False


def _import_lod2_files_in_parallel(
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

    return all(results)


def _iter_tile_origins_for_geom(
    geom,
    tile_size_m: int,
    offset_x_m: int = 0,
    offset_y_m: int = 0,
):
    """Yield lower-left tile origin coordinates in meters for all tiles
    intersecting the given geometry.
    """
    minx, miny, maxx, maxy = geom.bounds

    start_x = int((minx - offset_x_m) // tile_size_m) * tile_size_m + offset_x_m
    start_y = int((miny - offset_y_m) // tile_size_m) * tile_size_m + offset_y_m
    end_x = int((maxx - offset_x_m) // tile_size_m) * tile_size_m + offset_x_m
    end_y = int((maxy - offset_y_m) // tile_size_m) * tile_size_m + offset_y_m

    for x in range(start_x, end_x + tile_size_m, tile_size_m):
        for y in range(start_y, end_y + tile_size_m, tile_size_m):
            cell = box(x, y, x + tile_size_m, y + tile_size_m)
            if geom.intersects(cell):
                yield (x, y)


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


def _build_urls_for_single_ags(
    region_name: str,
    region_cfg: dict,
    ags_code: str,
    infdb: InfDB,
    log,
) -> list[str]:
    """Build tiled dataset URLs for one AGS only."""
    if region_cfg.get("status") != "active":
        log.info("%s: inactive, skipping.", region_name)
        return []

    base_url = str(region_cfg.get("base_url", "")).rstrip("/") + "/"
    tile_size_m = int(region_cfg.get("tile_size_m") or 0)
    template = region_cfg.get("filename_template")

    if not ags_code or not base_url or not tile_size_m or not template:
        log.warning("%s: incomplete tiled dataset configuration for AGS %s, skipping.", region_name, ags_code)
        return []

    clip_wkt, _, _ = utils.get_clip_geometry(target_crs=25832, infdb=infdb, state_prefix=ags_code)
    if not clip_wkt:
        log.info("%s: no scope geometry resolved for AGS %s, skipping.", region_name, ags_code)
        return []

    scope_geom = shapely_wkt.loads(clip_wkt)

    urls = []
    for x, y in _iter_tile_origins_for_geom(scope_geom, tile_size_m=tile_size_m):
        fname = template.format(
            e_km=x // 1000,
            n_km=y // 1000,
        )
        urls.append(base_url + fname)

    urls = sorted(set(urls))
    log.info("%s / AGS %s: %d intersecting tiles resolved.", region_name, ags_code, len(urls))
    return urls


def load(infdb: InfDB) -> bool:
    """Download LoD2 CityGML tiles for all active configured regions, import them via citydb,
    then create the flat LoD2 building table.

    Behavior:
    - Uses one shared CityGML folder for all configured regions.
    - Resolves scope geometry per region/state in EPSG:25832.
    - Computes intersecting tiles using regular grid logic.
    - Deduplicates URLs globally, so the same file is not downloaded twice.
    - Supports direct .gml files and .zip files containing .gml files.
    - Imports only the current-run files, not the whole folder.
    """
    log = infdb.get_worker_logger()

    try:
        if not utils.if_active("lod2", infdb):
            return True

        source_cfg = [infdb.get_toolname(), "sources", "lod2"]

        gml_path = infdb.get_config_path(source_cfg + ["path", "gml"], type="loader")
        os.makedirs(gml_path, exist_ok=True)

        nrw_cfg = infdb.get_config_value(source_cfg + ["nrw"]) or {}
        bavaria_cfg = infdb.get_config_value(source_cfg + ["bavaria"]) or {}
        bw_cfg = infdb.get_config_value(source_cfg + ["baden_wuerttemberg"]) or {}
        hesse_bergstrasse_cfg = infdb.get_config_value(source_cfg + ["hesse_bergstrasse"]) or {}

        urls = []
        urls.extend(_build_urls_for_region("NRW", nrw_cfg, infdb, log))
        urls.extend(_build_urls_for_region("Bavaria", bavaria_cfg, infdb, log))
        urls.extend(_build_urls_for_region("Baden-Württemberg", bw_cfg, infdb, log))
        urls.extend(_build_url_for_hesse_bergstrasse(hesse_bergstrasse_cfg, log))

        urls = sorted(set(urls))
        log.info("LoD2: %d unique tiles to download across all active regions.", len(urls))

        if not urls:
            log.warning("LoD2: no tiles resolved for any active region; skipping import.")
            return True

        # Download all unique tiles into one shared folder.
        # NRW / Bavaria download .gml files.
        # Baden-Württemberg and Hesse Bergstrasse download .zip files.
        # No per-file segmentation: parallel range requests were observed to
        # mix different server-side file versions into one corrupted tile.
        # aria2c still downloads several files concurrently.
        missing_urls = utils.download_aria2c_many(
            infdb,
            urls,
            output_dir=gml_path,
            connections=1,
            max_connection_per_server=1,
            allow_missing=True,
        )
        _redownload_invalid_gml_tiles(infdb, urls, gml_path, log)

        # Resolve only the files for the current run / current scope.
        # ZIP files are extracted into the same CityGML folder and their
        # extracted .gml files are returned.
        gml_files = _urls_to_local_citygml_paths(urls, gml_path, log, missing_urls=missing_urls)

        if not gml_files:
            raise RuntimeError("LoD2: downloads produced no usable GML files for current scope")

        success = _import_lod2_files_in_parallel(
            infdb=infdb,
            gml_files=gml_files,
            batch_size=200,
            processes=utils.get_number_processes(infdb),
        )

        if not success:
            raise RuntimeError("LoD2: one or more import batches failed")

        # Flat building tables (building_view / building_surface) are created
        # centrally in main.py via utils.create_building_tables() after all
        # citydb imports finish.

        log.info("LoD2 data loaded successfully")
        sys.exit(0)

    except Exception:
        log.exception("An error occurred while processing LoD2 data")
        sys.exit(1)

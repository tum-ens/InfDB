"""
PFA (Plattform für Abwärme) postal code aggregation import.

Downloads waste heat potential data from BfEE, aggregates by postal code,
and writes the result with geometry to the infdb database.
"""

import json
import logging
import os

import geopandas as gpd
import pandas as pd
import requests
from infdb import InfDB
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine

_TIMEOUT_SHORT: int = 30
_TIMEOUT_LONG: int = 120
_CHUNK_SIZE: int = 8192
_EXCEL_SKIP_ROWS: int = 1


def _get_remote_version(landing_page_url: str, version_pattern: str, log: logging.Logger) -> int | None:
    """
    Reads the current version number of the BfEE Excel file from the landing page.

    Args:
        landing_page_url: URL of the BfEE landing page
        version_pattern: HTML pattern preceding the version number on the landing page
        log: Logger instance

    Returns:
        Current version number as integer, or None if it could not be determined
    """
    log.info('PFA: Fetching version from server...')
    response = requests.get(landing_page_url, timeout=_TIMEOUT_SHORT)
    response.raise_for_status()

    version_pos = response.text.find(version_pattern)
    if version_pos == -1:
        log.warning('PFA: Could not find version number on landing page – proceeding without version')
        return None

    start = version_pos + len(version_pattern)
    end = start
    while end < len(response.text) and response.text[end].isdigit():
        end += 1

    version = int(response.text[start:end])
    log.info(f'PFA: Version: v{version}')
    return version


def _download_excel(
    remote_version: int | None,
    download_url_base: str,
    excel_filename_template: str,
    log: logging.Logger,
) -> str:
    """
    Downloads the BfEE Excel file unconditionally.

    Always fetches the current version from the server and saves it
    using the versioned filename derived from the template.
    If no version number is available, falls back to a fixed filename
    and downloads without appending a version to the URL.

    Args:
        remote_version: Current version number from the server, or None if unknown
        download_url_base: Base URL for the download (version is appended if known)
        excel_filename_template: Filename template with {version} placeholder
        log: Logger instance

    Returns:
        Path to the downloaded Excel file
    """
    if remote_version is not None:
        versioned_file = excel_filename_template.format(version=remote_version)
        url = download_url_base + str(remote_version)
    else:
        versioned_file = excel_filename_template.format(version='unknown')
        url = download_url_base

    log.info(f'PFA: Downloading v{remote_version}...')
    response = requests.get(url, stream=True, timeout=_TIMEOUT_LONG)
    response.raise_for_status()

    with open(versioned_file, 'wb') as f:
        for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
            if chunk:
                f.write(chunk)

    log.info(f'PFA: Saved: {versioned_file}')
    return versioned_file


def _clean_column_name(column_name: str) -> str:
    """
    Cleans a column name from the BfEE Excel for use in PostgreSQL.

    Replaces special characters, umlauts, spaces, and line breaks.
    Converts to snake_case lowercase.

    Args:
        column_name: Original column name from the Excel file

    Returns:
        Cleaned column name
    """
    col = column_name
    col = col.replace('-\n', '_')
    col = col.replace('\n', ' ')
    col = col.replace('  ', ' ')
    col = col.replace('.', ' ')
    col = col.strip()
    col = col.replace(' ', '_')
    col = col.replace('-', '_')
    col = col.replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue')
    col = col.replace('Ä', 'Ae').replace('Ö', 'Oe').replace('Ü', 'Ue')
    col = col.replace('ß', 'ss')
    col = col.replace('°', 'grad_')
    col = col.replace('(', '').replace(')', '')
    col = col.lower()
    return col


def _load_and_clean_pfa_data(
    excel_path: str,
    excel_sheet: str,
    log: logging.Logger,
) -> pd.DataFrame:
    """
    Loads the BfEE Excel file and cleans the data.

    Replaces missing values with None, normalizes column names,
    and ensures PLZ is always 5 digits (zero-padded).

    Args:
        excel_path: Path to the Excel file
        excel_sheet: Name of the sheet to load
        log: Logger instance

    Returns:
        Cleaned DataFrame
    """
    if not os.path.exists(excel_path):
        raise FileNotFoundError(f'PFA: Excel file not found: {excel_path}')

    log.info(f'PFA: Loading Excel file: {excel_path}')
    df = pd.read_excel(excel_path, skiprows=_EXCEL_SKIP_ROWS, sheet_name=excel_sheet)
    df = df.where(pd.notna(df), other=None)
    df.columns = [_clean_column_name(col) for col in df.columns]
    df['plz'] = df['plz'].astype(int).astype(str).str.zfill(5)
    log.info(f'PFA: {len(df)} rows loaded')
    return df


def _aggregate_pfa_by_plz(df: pd.DataFrame, log: logging.Logger) -> pd.DataFrame:
    """
    Aggregates PFA data by postal code (PLZ).

    Calculates sums for heat quantity and maximum power per PLZ.
    All individual records per PLZ are stored as a JSON array
    in the 'records' field (JSONB-compatible).

    Args:
        df: Cleaned PFA DataFrame from _load_and_clean_pfa_data()
        log: Logger instance

    Returns:
        Aggregated DataFrame with columns: plz, waermemenge_summe_kwh_a,
        max_leistung_summe_kw, records
    """
    log.info('PFA: Aggregating data by postal code...')

    summen = df.groupby('plz').agg({
        'waermemenge_pro_jahr_in_kwh/a': 'sum',
        'maximale_thermische_leistung_in_kw': 'sum',
    }).reset_index()
    summen.columns = ['plz', 'waermemenge_summe_kwh_a', 'max_leistung_summe_kw']

    def _clean_nan(records):
        return [
            {k: (None if isinstance(v, float) and pd.isna(v) else v)
             for k, v in r.items()}
            for r in records
        ]

    aggregated = (
        df
        .groupby('plz')
        .apply(lambda g: g.to_dict('records'), include_groups=False)
        .reset_index(name='records')
    )
    aggregated['records'] = aggregated['records'].apply(
        lambda recs: json.dumps(_clean_nan(recs)))
    aggregated = aggregated.merge(summen, on='plz')

    log.info(f'PFA: {len(aggregated)} postal code areas aggregated')
    return aggregated


def _load_plz_geometry(
    engine: Engine,
    plz_source_schema: str,
    plz_source_table: str,
    log: logging.Logger,
) -> gpd.GeoDataFrame:
    """
    Loads PLZ geometries from the database.

    Args:
        engine: SQLAlchemy Engine
        plz_source_schema: Schema of the PLZ source table
        plz_source_table: Name of the PLZ source table
        log: Logger instance

    Returns:
        GeoDataFrame with columns plz and geom
    """
    log.info('PFA: Loading postal code geometries from database...')
    sql_query = f'SELECT plz, geom FROM {plz_source_schema}.{plz_source_table}'
    plz_gdf = gpd.read_postgis(sql_query, con=engine)

    if 'geometry' in plz_gdf.columns:
        plz_gdf = plz_gdf.rename(columns={'geometry': 'geom'})

    plz_gdf['plz'] = pd.to_numeric(plz_gdf['plz'], errors='coerce').astype(str).str.zfill(5)
    log.info(f'PFA: {len(plz_gdf)} postal code geometries loaded')
    return plz_gdf


def _merge_pfa_with_geometry(
    pfa_df: pd.DataFrame,
    plz_gdf: gpd.GeoDataFrame,
    log: logging.Logger,
) -> gpd.GeoDataFrame:
    """
    Joins aggregated PFA data with PLZ geometries.

    Performs an inner join on PLZ — PLZ without PFA data
    and PFA data without geometry are excluded.

    Args:
        pfa_df: Aggregated PFA DataFrame from _aggregate_pfa_by_plz()
        plz_gdf: GeoDataFrame with PLZ geometries from _load_plz_geometry()
        log: Logger instance

    Returns:
        GeoDataFrame with columns: plz, waermemenge_summe_kwh_a,
        max_leistung_summe_kw, records, geom
    """
    log.info('PFA: Joining PFA data with geometries...')

    df = plz_gdf.merge(pfa_df, on='plz', how='inner')
    gdf = gpd.GeoDataFrame(df, geometry='geom', crs=getattr(plz_gdf, 'crs', None))

    if gdf.crs is None and getattr(plz_gdf, 'crs', None) is not None:
        gdf.set_crs(plz_gdf.crs, inplace=True)

    gdf = gdf[['plz', 'waermemenge_summe_kwh_a', 'max_leistung_summe_kw', 'records', 'geom']]
    log.info(f'PFA: {len(gdf)} records with geometry created')
    return gdf


def _export_to_postgis(
    gdf: gpd.GeoDataFrame,
    engine: Engine,
    schema: str,
    table: str,
    log: logging.Logger,
) -> None:
    """
    Writes the final GeoDataFrame to a PostGIS table.

    Replaces the table if it already exists (if_exists='replace').
    The 'records' field is stored as JSONB.

    Args:
        gdf: GeoDataFrame from _merge_pfa_with_geometry()
        engine: SQLAlchemy Engine
        schema: Target schema
        table: Target table name
        log: Logger instance
    """
    log.info(f'PFA: Exporting to {schema}.{table}')
    gdf.to_postgis(
        name=table,
        con=engine,
        schema=schema,
        if_exists='replace',
        index=False,
        dtype={'records': JSONB},
    )
    log.info(f'PFA: {len(gdf)} rows written to {schema}.{table}')


def run_pfa_import(infdb: InfDB) -> None:
    """
    Runs the full PFA import workflow.

    Fetches the current version from the BfEE landing page, downloads the Excel file,
    aggregates heat potential data by postal code, joins with PLZ geometries from the
    database, and writes the result to PostGIS. The Excel file is deleted after a
    successful import.

    Args:
        infdb: Initialized InfDB instance
    """
    log = infdb.get_logger()

    LANDING_PAGE_URL    = infdb.get_config_value(['pfa', 'landing_page_url'], insert_toolname=True)
    VERSION_PATTERN     = infdb.get_config_value(['pfa', 'landing_page_version_pattern'], insert_toolname=True)
    DOWNLOAD_URL_BASE   = infdb.get_config_value(['pfa', 'download_url_base'], insert_toolname=True)
    EXCEL_SHEET         = infdb.get_config_value(['pfa', 'excel_sheet'], insert_toolname=True)
    OUTPUT_SCHEMA       = infdb.get_config_value(['data', 'output_schema'], insert_toolname=True)
    INPUT_SCHEMA        = infdb.get_config_value(['data', 'input_schema'], insert_toolname=True)
    OUTPUT_TABLE        = infdb.get_config_value(['pfa', 'output_table'], insert_toolname=True)
    PLZ_SOURCE_TABLE    = infdb.get_config_value(['pfa', 'plz_source_table'], insert_toolname=True)
    EXCEL_FILENAME_TMPL = infdb.get_config_value(['pfa', 'excel_filename_template'], insert_toolname=True)

    engine = infdb.get_db_engine()

    try:
        log.info('PFA: === PFA POSTAL CODE AGGREGATION IMPORT ===')

        remote_version = _get_remote_version(LANDING_PAGE_URL, VERSION_PATTERN, log)
        excel_path = _download_excel(remote_version, DOWNLOAD_URL_BASE, EXCEL_FILENAME_TMPL, log)

        pfa_df = _load_and_clean_pfa_data(excel_path, EXCEL_SHEET, log)
        aggregated_df = _aggregate_pfa_by_plz(pfa_df, log)

        plz_gdf = _load_plz_geometry(engine, INPUT_SCHEMA, PLZ_SOURCE_TABLE, log)
        final_gdf = _merge_pfa_with_geometry(aggregated_df, plz_gdf, log)

        _export_to_postgis(final_gdf, engine, OUTPUT_SCHEMA, OUTPUT_TABLE, log)

        # Excel is deleted after successful export; on error it is kept for inspection
        os.remove(excel_path)
        log.info(f'PFA: Deleted: {excel_path}')
        log.info('PFA: Import completed successfully')

    except Exception as e:
        import traceback
        log.error(f'PFA: Fatal error: {e}\n{traceback.format_exc()}')
    finally:
        engine.dispose()

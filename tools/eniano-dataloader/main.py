"""
ENIANO Dataloader – entry point.

Runs the configured dataset importers:
  - mastr: MaStR bulk data export (XML → PostgreSQL)
  - pfa:   PFA waste heat potentials (Excel → PostGIS, aggregated by postal code)

Which importers are active is controlled via `datasets.mastr.enabled` /
`datasets.pfa.enabled` in the configuration file.

PFA orchestration is fully encapsulated in src/pfa_import.py.
MaStR orchestration spans multiple modules and is handled here in main.py.
"""

import glob
import os
import shutil
import time
import zipfile

from infdb import InfDB

from src.download import download_mastr_zip, ensure_xsd_files
from src.import_state import is_reload_due, mark_imported
from src.schema_parser import parse_xsd_schema
from src.xml_parser import infer_columns_from_xml
from src.db_import import import_table_from_xmls
from src.pfa_import import run_pfa_import
from src.zip_parser import (
    MAX_TABLE_NAME_LENGTH,
    analyze_zip_contents,
    cleanup_extracted_files,
    extract_table_files,
    filter_table_names,
    normalize_table_name,
)

TOOL_NAME = 'eniano-dataloader'


def run_mastr_import(infdb: InfDB) -> None:
    """
    Runs the complete MaStR import workflow.

    Args:
        infdb: Initialized InfDB instance
    """
    log = infdb.get_logger()

    SCHEMA_NAME = infdb.get_config_value(
        ['data', 'output_schema'], insert_toolname=True)
    MAX_RECORDS_PER_XML = infdb.get_config_value(
        ['mastr', 'max_records_per_xml'], insert_toolname=True)
    TABLE_LIMIT = infdb.get_config_value(
        ['mastr', 'table_limit'], insert_toolname=True)
    TABLE_FILTER_PATTERNS = infdb.get_config_value(
        ['mastr', 'table_filter_patterns'], insert_toolname=True) or []
    IGNORE_NOT_NULL = infdb.get_config_value(
        ['mastr', 'ignore_not_null_constraints'], insert_toolname=True)
    DELETE_XML_AFTER_IMPORT = infdb.get_config_value(
        ['mastr', 'delete_xml_after_import'], insert_toolname=True)
    DELETE_ZIP_AFTER_IMPORT = infdb.get_config_value(
        ['mastr', 'delete_mastr_zip_after_import'], insert_toolname=True)
    BASE_DIR = infdb.get_config_value(
        ['mastr', 'base_dir'], insert_toolname=True)
    TEMP_DIR = infdb.get_config_value(
        ['mastr', 'temp_dir'], insert_toolname=True)
    DOCS_ZIP_URL = infdb.get_config_value(
        ['mastr', 'docs_zip_url'], insert_toolname=True)
    DOWNLOAD_PAGE_URL = infdb.get_config_value(
        ['mastr', 'download_page_url'], insert_toolname=True)
    DOWNLOAD_URL_PREFIX = infdb.get_config_value(
        ['mastr', 'download_url_prefix'], insert_toolname=True)
    RELOAD_PERIOD_DAYS = infdb.get_config_value(
        ['mastr', 'reload_period_days'], insert_toolname=True)

    time_tracking = {
        'download_seconds': 0.0,
        'extraction_seconds': 0.0,
        'database_import_seconds': 0.0,
    }
    STATE_FILE = os.path.join(BASE_DIR, 'import_state.json')

    engine = None
    try:
        total_start = time.time()
        log.info(f'MaStR: Starting {TOOL_NAME}')

        # ===== DOWNLOAD (only if reload is due) =====
        xsd_dir = os.path.join(BASE_DIR, 'xsd')

        if is_reload_due('mastr', RELOAD_PERIOD_DAYS, STATE_FILE, log):
            download_start = time.time()
            zip_path = download_mastr_zip(
                output_dir=BASE_DIR,
                download_page_url=DOWNLOAD_PAGE_URL,
                download_url_prefix=DOWNLOAD_URL_PREFIX,
                log=log,
            )
            time_tracking['download_seconds'] += (time.time() - download_start)
            if not zip_path:
                log.error('MaStR: Download failed')
                return

            if os.path.exists(xsd_dir):
                shutil.rmtree(xsd_dir)

            if not ensure_xsd_files(xsd_dir, DOCS_ZIP_URL, log):
                log.error('MaStR: XSD files could not be provided')
                return
        else:
            # Use existing ZIP
            existing_zips = sorted(
                glob.glob(os.path.join(BASE_DIR, 'Gesamtdatenexport_*.zip')),
                key=os.path.getmtime, reverse=True,
            )
            if not existing_zips:
                log.warning('MaStR: No existing ZIP found – skipping')
                return
            zip_path = existing_zips[0]
            log.info(f'MaStR: Using existing ZIP: {os.path.basename(zip_path)}')

            if not os.path.exists(xsd_dir) or not os.listdir(xsd_dir):
                if not ensure_xsd_files(xsd_dir, DOCS_ZIP_URL, log):
                    log.error('MaStR: XSD files could not be provided')
                    return

        tables_info = analyze_zip_contents(zip_path, xsd_dir)
        table_names = sorted(tables_info.keys())
        table_names = filter_table_names(table_names, TABLE_FILTER_PATTERNS)

        if TABLE_LIMIT is not None:
            table_names = table_names[:TABLE_LIMIT]

        log.info(f'MaStR: Tables to import: {len(table_names)}')

        if not table_names:
            if TABLE_FILTER_PATTERNS:
                log.warning(f'MaStR: No tables found matching: {TABLE_FILTER_PATTERNS}')
            else:
                log.warning('MaStR: No tables found')
            return

        # ===== DATABASE SETUP =====
        os.makedirs(TEMP_DIR, exist_ok=True)
        engine = infdb.get_db_engine()

        tables_imported = 0
        rows_imported = 0
        tables_failed = 0

        # ===== IMPORT TABLES =====
        for idx, table_base_name in enumerate(table_names, 1):
            log.info(f'MaStR: [{idx}/{len(table_names)}] TABLE: {table_base_name}')

            table_info = tables_info[table_base_name]

            if not table_info['xml_files']:
                log.warning(f'MaStR: Table {table_base_name} has 0 XMLs – skipped')
                tables_failed += 1
                continue

            if not table_info['xsd']:
                log.warning('MaStR: No XSD found – inferring columns from XML')
                first_xml_in_zip = table_info['xml_files'][0]
                with zipfile.ZipFile(zip_path, 'r') as zf:
                    zf.extract(first_xml_in_zip, TEMP_DIR)
                first_xml_path = os.path.join(TEMP_DIR, first_xml_in_zip)
                column_defs = infer_columns_from_xml(first_xml_path)
                if not column_defs:
                    log.error('MaStR: Could not infer columns – skipped')
                    tables_failed += 1
                    continue
                log.info(f'MaStR: {len(column_defs)} columns inferred')
            else:
                try:
                    column_defs = parse_xsd_schema(
                        table_info['xsd'],
                        ignore_not_null=IGNORE_NOT_NULL,
                        table_name=table_base_name,
                    )
                    log.info(f'MaStR: XSD parsed: {len(column_defs)} columns')
                except Exception as e:
                    log.error(f'MaStR: ERROR parsing XSD: {e}')
                    tables_failed += 1
                    continue

            table_name = normalize_table_name(table_base_name, MAX_TABLE_NAME_LENGTH)
            log.info(
                f'MaStR: Normalized name: {table_name}, '
                f'XML files: {len(table_info["xml_files"])}',
            )

            extracted = None
            extraction_start = time.time()
            try:
                extracted = extract_table_files(zip_path, table_info, TEMP_DIR)
                if not extracted['xml_files']:
                    log.error('MaStR: Could not extract files')
                    tables_failed += 1
                    continue
                time_tracking['extraction_seconds'] += (time.time() - extraction_start)
                log.info(f'MaStR: {len(extracted["xml_files"])} XMLs extracted')
            except Exception as e:
                log.error(f'MaStR: ERROR during extraction: {e}')
                tables_failed += 1
                if extracted is not None and extracted['xml_files']:
                    try:
                        cleanup_extracted_files(extracted)
                    except Exception:
                        pass
                continue

            try:
                db_start = time.time()
                rows = import_table_from_xmls(
                    table_name=table_name,
                    column_definitions=column_defs,
                    xml_paths=extracted['xml_files'],
                    engine=engine,
                    schema_name=SCHEMA_NAME,
                    log=log,
                    max_records=MAX_RECORDS_PER_XML,
                )
                time_tracking['database_import_seconds'] += (time.time() - db_start)

                if rows > 0:
                    tables_imported += 1
                    rows_imported += rows
                    log.info(f'MaStR: SUCCESS: {rows:,} rows imported')
                else:
                    tables_failed += 1

            except Exception as e:
                import traceback
                log.error(f'MaStR: ERROR during import: {e}\n{traceback.format_exc()}')
                tables_failed += 1

            if DELETE_XML_AFTER_IMPORT:
                try:
                    cleanup_extracted_files(extracted)
                except Exception as e:
                    log.warning(f'MaStR: Could not delete files: {e}')

        if DELETE_ZIP_AFTER_IMPORT and os.path.exists(zip_path):
            try:
                os.remove(zip_path)
                log.info(f'MaStR: Deleted MaStR ZIP: {zip_path}')
            except Exception as e:
                log.warning(f'MaStR: Could not delete MaStR ZIP: {e}')
            if os.path.exists(xsd_dir):
                try:
                    shutil.rmtree(xsd_dir)
                    log.info(f'MaStR: Deleted XSD directory: {xsd_dir}')
                except Exception as e:
                    log.warning(f'MaStR: Could not delete XSD directory: {e}')

        # ===== SUMMARY =====
        total_duration = time.time() - total_start
        dl = time_tracking['download_seconds'] / 60
        ex = time_tracking['extraction_seconds'] / 60
        db = time_tracking['database_import_seconds'] / 60
        log.info(
            f'MaStR: IMPORT COMPLETED | '
            f'tables: {tables_imported} ok / {tables_failed} failed | '
            f'rows: {rows_imported:,} | '
            f'download: {dl:.2f} min | extraction: {ex:.2f} min | '
            f'db import: {db:.2f} min | total: {total_duration / 60:.2f} min',
        )
        mark_imported('mastr', os.path.basename(zip_path), STATE_FILE, log)

    except Exception as e:
        import traceback
        log.error(f'MaStR: FATAL ERROR: {e}\n{traceback.format_exc()}')
    finally:
        if os.path.exists(TEMP_DIR):
            shutil.rmtree(TEMP_DIR)
            log.info(f'MaStR: Temp directory cleared: {TEMP_DIR}')
        if engine is not None:
            engine.dispose()


def main():
    """
    Entry point. Initializes InfDB, reads dataset flags from config,
    and runs the enabled importers (MaStR and/or PFA).
    """
    infdb = InfDB(
        tool_name=TOOL_NAME,
        config_path='configs/config-eniano-dataloader.yml',
    )
    log = infdb.get_logger()
    log.info(f'Starting {TOOL_NAME}')

    mastr_enabled = infdb.get_config_value(
        ['datasets', 'mastr', 'enabled'], insert_toolname=True)
    pfa_enabled = infdb.get_config_value(
        ['datasets', 'pfa', 'enabled'], insert_toolname=True)

    log.info(f'Datasets: mastr={mastr_enabled}, pfa={pfa_enabled}')

    output_schema = infdb.get_config_value(
        ['data', 'output_schema'], insert_toolname=True)
    infdb.connect().execute_sql_files(
        'sql', format_params={'output_schema': output_schema})

    try:
        if mastr_enabled:
            run_mastr_import(infdb)

        if pfa_enabled:
            run_pfa_import(infdb)
    except Exception as e:
        log.error(f'Error: {e}')
        infdb.stop_logger()
        raise e
    finally:
        infdb.stop_logger()


if __name__ == '__main__':
    main()

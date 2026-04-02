"""
ZIP analysis, extraction and cleanup for the MaStR import.
"""

import os
import re
import zipfile
from fnmatch import fnmatch

MAX_TABLE_NAME_LENGTH = 60


def _natural_sort_key(filename: str) -> list:
    """
    Sort key for natural ordering (e.g. _1, _2, ..., _10 instead of _1, _10, _2).

    Args:
        filename: File name to generate sort key for

    Returns:
        List of strings and integers for correct numeric sort order
    """
    parts = re.split(r'(\d+)', filename)
    return [int(part) if part.isdigit() else part for part in parts]


def normalize_table_name(table_name: str, max_length: int = 60) -> str:
    """
    Normalizes a MaStR table name for use as a PostgreSQL table name.

    Converts to lowercase, replaces dots with underscores,
    and truncates to max_length characters.

    Args:
        table_name: Original table name from the MaStR ZIP
        max_length: Maximum length of the PostgreSQL table name

    Returns:
        Normalized table name
    """
    name = table_name.lower().replace('.', '_')
    if len(name) > max_length:
        name = name[:max_length]
    return name


def analyze_zip_contents(zip_path: str, xsd_dir: str) -> dict:
    """
    Analyzes the contents of a MaStR ZIP and groups XML files by table.

    Identifies related XML files by name pattern
    (e.g. EinheitenSolar_1.xml ... EinheitenSolar_58.xml → table EinheitenSolar).
    Looks up the corresponding XSD file for each table in xsd_dir.

    Args:
        zip_path: Path to the MaStR ZIP
        xsd_dir: Directory containing XSD schema files

    Returns:
        Dict with table name as key and {'xsd': path|None, 'xml_files': [paths]} as value
    """
    tables = {}

    with zipfile.ZipFile(zip_path, 'r') as zip_file:
        xml_files = [f for f in zip_file.namelist() if f.endswith('.xml')]

        for xml_path in xml_files:
            filename = os.path.basename(xml_path)
            name_without_ext = os.path.splitext(filename)[0]
            table_name = re.sub(r'_\d+$', '', name_without_ext)

            if table_name not in tables:
                tables[table_name] = {'xsd': None, 'xml_files': []}
            tables[table_name]['xml_files'].append(xml_path)

    for table_name in tables:
        xsd_path = os.path.join(xsd_dir, f'{table_name}.xsd')
        if os.path.exists(xsd_path):
            tables[table_name]['xsd'] = xsd_path
        else:
            print(f'  WARNING: No XSD found for {table_name}')

    for table_name in tables:
        tables[table_name]['xml_files'] = sorted(
            tables[table_name]['xml_files'], key=_natural_sort_key
        )

    print('\nTables found:')
    for table_name, info in sorted(tables.items()):
        xsd_status = 'OK' if info['xsd'] else 'no XSD'
        print(f'  {table_name:40s} {len(info["xml_files"]):3d} XML(s)  {xsd_status}')

    return tables


def filter_table_names(table_names: list, filter_patterns: list) -> list:
    """
    Filters table names by glob patterns.

    If filter_patterns is empty, all table names are returned.

    Args:
        table_names: List of all available table names
        filter_patterns: Glob patterns (e.g. ['EinheitenSolar', 'Einheiten*'])

    Returns:
        Filtered list of table names
    """
    if not filter_patterns:
        return table_names

    filtered = []
    for name in table_names:
        for pattern in filter_patterns:
            if fnmatch(name, pattern):
                filtered.append(name)
                break
    return filtered


def extract_table_files(zip_path: str, table_info: dict, extraction_dir: str) -> dict:
    """
    Extracts the XML files for a single table from the MaStR ZIP.

    Args:
        zip_path: Path to the MaStR ZIP
        table_info: Table info dict from analyze_zip_contents()
        extraction_dir: Target directory for the extracted XML files

    Returns:
        Dict with {'xsd': path, 'xml_files': [extracted paths]}
    """
    os.makedirs(extraction_dir, exist_ok=True)
    extracted = {'xsd': table_info['xsd'], 'xml_files': []}

    with zipfile.ZipFile(zip_path, 'r') as zip_file:
        for xml_file_in_zip in table_info['xml_files']:
            zip_file.extract(xml_file_in_zip, extraction_dir)
            extracted_path = os.path.join(extraction_dir, xml_file_in_zip)
            if os.path.exists(extracted_path):
                extracted['xml_files'].append(extracted_path)

    return extracted


def cleanup_extracted_files(extracted_files: dict) -> None:
    """
    Deletes extracted XML files after import.

    Args:
        extracted_files: Dict from extract_table_files() containing 'xml_files' list
    """
    for xml_path in extracted_files['xml_files']:
        if os.path.exists(xml_path):
            os.remove(xml_path)

"""
Streaming XML parser for the MaStR import.
"""

import logging

import pandas as pd
from lxml import etree
from sqlalchemy import String


def infer_columns_from_xml(xml_path: str) -> list[dict]:
    """
    Infers column definitions from the first record in an XML file.

    Used as a fallback when no XSD schema is available. All columns are typed
    as String and nullable. Column names are taken from the child element tags
    of the first parent element found.

    Args:
        xml_path: Path to the XML file to inspect

    Returns:
        List of column definition dicts with keys 'name', 'type', 'nullable',
        or an empty list if no records are found.
    """
    for _, elem in etree.iterparse(xml_path, events=('end',)):
        if len(elem) > 0:
            columns = []
            for child in elem:
                col_name = child.tag.split('}')[1] if '}' in child.tag else child.tag
                columns.append({'name': col_name, 'type': String, 'nullable': True})
            return columns
    return []


def parse_xml_to_dataframe(xml_path: str, column_names: list,
                           log: logging.Logger,
                           max_records: int = None) -> pd.DataFrame:
    """
    Parses a MaStR XML file into a pandas DataFrame using streaming.

    Uses lxml.iterparse for memory-efficient streaming.
    Detects the record element name from the first child element.
    Missing fields are filled with None.

    Args:
        xml_path: Path to the XML file
        column_names: Expected column names (from XSD or inference)
        log: Logger instance
        max_records: Maximum number of records to read (None = all)

    Returns:
        DataFrame with column_names as columns
    """
    records = []

    element_name = None
    try:
        for _, elem in etree.iterparse(xml_path, events=('start',)):
            for child in elem:
                tag = child.tag.split('}')[1] if '}' in child.tag else child.tag
                element_name = tag
                break
            break
    except Exception as e:
        log.warning(f'MaStR: Could not detect element name in {xml_path}: {e}')

    if not element_name:
        log.warning(f'MaStR: No element name found in {xml_path} – skipping file')
        return pd.DataFrame(columns=column_names)

    try:
        context = etree.iterparse(xml_path, events=('end',), tag=f'{{*}}{element_name}')
        column_set = set(column_names)

        for _, elem in context:
            record = {col: None for col in column_names}
            for child in elem:
                tag = child.tag.split('}')[1] if '}' in child.tag else child.tag
                if tag in column_set and child.text:
                    record[tag] = child.text.strip()

            records.append(record)
            elem.clear()
            while elem.getprevious() is not None:
                del elem.getparent()[0]

            if max_records and len(records) >= max_records:
                break

    except Exception as e:
        log.warning(f'MaStR: XML parsing crashed for {xml_path}: {e} '
                    f'– returning {len(records)} records collected so far')

    return pd.DataFrame(records, columns=column_names)

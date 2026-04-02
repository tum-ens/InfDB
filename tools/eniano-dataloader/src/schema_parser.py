"""
XSD schema parsing for the MaStR import.
"""

from lxml import etree
from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, Float,
    Integer, Numeric, SmallInteger, String, Text,
)
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION


XSD_TYPE_MAP = {
    'string':             String,
    'normalizedString':   String,
    'token':              String,
    'boolean':            Boolean,
    'decimal':            Numeric,
    'float':              Float,
    'double':             DOUBLE_PRECISION,
    'integer':            BigInteger,
    'positiveInteger':    BigInteger,
    'nonNegativeInteger': BigInteger,
    'long':               BigInteger,
    'int':                Integer,
    'byte':               SmallInteger,
    'short':              SmallInteger,
    'date':               Date,
    'dateTime':           DateTime,
    'time':               String,
    'gYear':              Integer,
    'anyURI':             Text,
}

XSD_NS = '{http://www.w3.org/2001/XMLSchema}'


def parse_xsd_schema(xsd_path: str, ignore_not_null: bool = True,
                     table_name: str = None) -> list[dict]:
    """
    Parses an XSD schema file and returns column definitions.

    Args:
        xsd_path: Path to the XSD file
        ignore_not_null: If True, all columns are set to nullable
        table_name: Optional table name for error messages

    Returns:
        List of column definition dicts with keys 'name', 'type', 'nullable'
    """
    tree = etree.parse(xsd_path)
    root = tree.getroot()

    columns = []
    seen_names = set()

    elements = root.findall(f'.//{XSD_NS}element[@name]')
    complex_types = root.findall(f'.//{XSD_NS}complexType/{XSD_NS}sequence/{XSD_NS}element[@name]')
    elements.extend(complex_types)

    # Filter out structural container elements (root wrapper like "EinheitenSolar"
    # and record wrappers like "EinheitSolar")
    elements = [
        e for e in elements
        if e.find(f'{XSD_NS}complexType') is None
    ]

    for elem in elements:
        col_name = elem.get('name')
        if not col_name or col_name in seen_names:
            continue
        seen_names.add(col_name)

        xsd_type = elem.get('type')
        if xsd_type is None:
            restriction = elem.find(f'.//{XSD_NS}restriction')
            if restriction is not None:
                xsd_type = restriction.get('base', 'string')
            else:
                xsd_type = 'string'
        if ':' in xsd_type:
            xsd_type = xsd_type.split(':')[1]

        sql_type = XSD_TYPE_MAP.get(xsd_type, String)

        min_occurs = elem.get('minOccurs', '1')
        nullable = ignore_not_null or min_occurs == '0'

        columns.append({'name': col_name, 'type': sql_type, 'nullable': nullable})

    return columns

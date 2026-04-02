"""
MaStR import logic: PostgreSQL COPY-insert and XML-to-database pipeline.
"""

import csv
import logging
import os
import time
from io import StringIO

import pandas as pd
from sqlalchemy import Text

from src.xml_parser import parse_xml_to_dataframe


def psql_copy_insert(schema_name: str):
    """
    Returns a pandas-compatible COPY insert method.

    The returned function is passed as the `method` parameter to
    pandas.DataFrame.to_sql() and uses PostgreSQL COPY instead of
    INSERT for bulk insert performance.

    Args:
        schema_name: PostgreSQL schema name for the search_path

    Returns:
        Callable: Insert function compatible with pandas to_sql(method=...)
    """

    def _insert(table, conn, keys, data_iter):
        dbapi_conn = conn.connection

        with dbapi_conn.cursor() as cursor:
            cursor.execute(f"SET search_path TO {schema_name}, public")

            buffer = StringIO()
            writer = csv.writer(buffer)
            writer.writerows(data_iter)
            buffer.seek(0)

            columns = ', '.join([f'"{k}"' for k in keys])

            if table.schema:
                table_ref = f'{table.schema}.{table.name}'
            else:
                table_ref = table.name

            sql = f"COPY {table_ref} ({columns}) FROM STDIN WITH (FORMAT CSV, NULL '')"
            cursor.copy_expert(sql=sql, file=buffer)

    return _insert


def import_table_from_xmls(table_name: str, column_definitions: list,
                           xml_paths: list, engine, schema_name: str,
                           log: logging.Logger,
                           max_records: int = None) -> int:
    """
    Imports all XML files for a table into the database.

    Args:
        table_name: Normalized PostgreSQL table name
        column_definitions: Column definitions from parse_xsd_schema()
        xml_paths: List of extracted XML file paths
        engine: SQLAlchemy Engine
        schema_name: PostgreSQL schema name
        log: Logger instance
        max_records: Maximum records per XML file (None = all)

    Returns:
        int: Total number of imported rows
    """
    column_names = [col['name'] for col in column_definitions]
    num_files = len(xml_paths)
    total_rows = 0

    dtype_dict = {}
    for col in column_definitions:
        col_type = col['type']
        if col_type is str or col_type == str:
            dtype_dict[col['name']] = Text()
        elif callable(col_type):
            dtype_dict[col['name']] = col_type()
        else:
            dtype_dict[col['name']] = col_type

    copy_method = psql_copy_insert(schema_name)
    if_exists_mode = 'replace'

    for idx, xml_path in enumerate(xml_paths, 1):
        parse_start = time.time()
        dataframe = parse_xml_to_dataframe(xml_path, column_names, log, max_records)
        parse_duration = time.time() - parse_start

        if dataframe.empty:
            continue

        dataframe_clean = dataframe[column_names].copy()
        dataframe_clean = dataframe_clean.replace({
            pd.NA: None,
            pd.NaT: None,
            float('nan'): None,
        })

        rows_in_file = len(dataframe_clean)

        db_start = time.time()
        dataframe_clean.to_sql(
            table_name,
            engine,
            schema=schema_name,
            if_exists=if_exists_mode,
            index=False,
            dtype=dtype_dict,
            method=copy_method,
        )
        db_duration = time.time() - db_start

        del dataframe
        del dataframe_clean

        print(f'  [{idx}/{num_files}] {os.path.basename(xml_path)}: '
              f'{rows_in_file:,} rows | '
              f'parse: {max(0, parse_duration):.1f}s, write: {db_duration:.1f}s', flush=True)

        total_rows += rows_in_file
        if_exists_mode = 'append'

    return total_rows

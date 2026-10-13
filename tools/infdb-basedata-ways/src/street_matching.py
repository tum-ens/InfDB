"""Bridge the existing Python address keys to the ways tool's SQL join."""

from pathlib import Path

from pyinfdb.address import normalize_street_name


def _prepare_street_keys(client):
    rows = client.execute_query("""
        SELECT name AS street FROM temp_way_names WHERE name IS NOT NULL
        UNION
        SELECT name_kurz FROM temp_way_names WHERE name_kurz IS NOT NULL
        UNION
        SELECT street FROM temp_building_addresses WHERE street IS NOT NULL
    """)
    names = [row[0] for row in rows]
    keys = [normalize_street_name(name) for name in names]
    client.execute_query("""
        CREATE TEMP TABLE temp_street_keys (street text PRIMARY KEY, street_key text)
    """)
    # Keep source names intact and bind values, including quotes, as arrays.
    if names:
        client.execute_query(
            """
            INSERT INTO temp_street_keys (street, street_key)
            SELECT * FROM unnest(%s::text[], %s::text[])
        """,
            (names, keys),
        )
    client.execute_query("CREATE INDEX ON temp_street_keys(street_key)")


def execute_sql_scripts(client, sql_dir, format_params):
    """Retain lexicographic SQL order, generating keys after input preparation."""
    directory = Path(sql_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"SQL directory not found: {sql_dir}")
    for path in sorted(directory.glob("*.sql")):
        if path.name == "01_a_match_building_address.sql":
            _prepare_street_keys(client)
        client.execute_sql_files(sql_dir, file_list=[path.name], format_params=format_params)

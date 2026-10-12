import os


def load_tabula_elements(db, input_schema, log, opendata_schema="opendata"):
    """Prefer the shared raw catalogue; retain the legacy join for older databases."""
    exists = db.execute_query(
        "SELECT to_regclass(%s) IS NOT NULL", (f"{input_schema}.tabula_elements",)
    )[0][0]
    if exists:
        return db.get_pandas_sqlfile(
            os.path.join("sql", "02_get_central_tabula_elements.sql"),
            format_params={"input_schema": input_schema},
        )

    log.info("Central TABULA catalogue missing; using raw opendata TABULA sources")
    return db.get_pandas_sqlfile(
        os.path.join("sql", "02_get_tabula_elements.sql"),
        format_params={"opendata_schema": opendata_schema},
    )

"""Publish Census 2022 categories without dropping dependent compatibility views."""

RESOLUTIONS = ("100m", "1km", "10km")
GRID_COLUMNS = ("gitter_id", "x_mp", "y_mp")


def _quote(name):
    if len(name.encode("utf-8")) > 63:
        raise ValueError(f"PostgreSQL identifier is too long: {name}")
    return '"' + name.replace('"', '""') + '"'


def _table(schema, name):
    return f"{_quote(schema)}.{_quote(name)}"


def _columns(db, schema, table):
    return db.execute_query(
        """SELECT a.attname, format_type(a.atttypid, a.atttypmod)
           FROM pg_attribute a
           JOIN pg_class c ON c.oid = a.attrelid
           JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = %s AND c.relname = %s
             AND a.attnum > 0 AND NOT a.attisdropped
           ORDER BY a.attnum""",
        (schema, table),
    )


def _normalized(column, resolution):
    for name in GRID_COLUMNS:
        if column == f"{name}_{resolution}":
            return name
    return column


def publish_category(infdb, schema, prefix, year, category, loaded):
    """Merge loaded resolution tables and migrate any remaining legacy tables.

    `loaded` maps resolution to a private COPY output table. An empty mapping
    migrates existing tables without downloading data. Each category is atomic;
    a failed migration (including dependent views) leaves published data intact.
    Missing resolutions retain their data on subsequent imports.
    """
    if set(loaded) - set(RESOLUTIONS):
        raise ValueError("Unsupported Census 2022 resolution")
    target_name = f"{prefix}_{year}_{category}"
    target = _table(schema, target_name)
    with infdb.connect() as db:
        # InfdbClient defaults to autocommit; publication needs one transaction.
        db.conn.autocommit = False
        try:
            sources = dict(loaded)
            legacy_tables = {}
            view_columns = {}
            select_grants = {}
            for resolution in RESOLUTIONS:
                name = f"{prefix}_{year}_{resolution}_{category}"
                kinds = db.execute_query(
                    """SELECT c.relkind FROM pg_class c
                       JOIN pg_namespace n ON n.oid = c.relnamespace
                       WHERE n.nspname = %s AND c.relname = %s""",
                    (schema, name),
                )
                if kinds and kinds[0][0] in ("r", "p"):
                    legacy_tables[resolution] = name
                    sources.setdefault(resolution, name)
                    select_grants[resolution] = db.execute_query(
                        """SELECT COALESCE(r.rolname, 'PUBLIC'), a.is_grantable
                           FROM pg_class c
                           JOIN pg_namespace n ON n.oid = c.relnamespace
                           CROSS JOIN LATERAL aclexplode(c.relacl) a
                           LEFT JOIN pg_roles r ON r.oid = a.grantee
                           WHERE n.nspname = %s AND c.relname = %s
                             AND a.privilege_type = 'SELECT'""",
                        (schema, name),
                    )
                elif kinds and kinds[0][0] != "v":
                    raise ValueError(f"Expected a Census table or compatibility view: {name}")
                if kinds:
                    view_columns[resolution] = _columns(db, schema, name)

            if not sources:
                db.conn.commit()
                return

            source_columns = {}
            types = {}
            for resolution, name in sources.items():
                columns = _columns(db, schema, name)
                normalized = [_normalized(c, resolution) for c, _ in columns]
                if len(set(normalized)) != len(normalized) or "resolution" in normalized:
                    raise ValueError(f"Conflicting Census columns in {name}")
                if not {"gitter_id", "x_mp", "y_mp", "geom"}.issubset(normalized):
                    raise ValueError(f"Missing Census grid columns in {name}")
                source_columns[resolution] = columns
                for (column, data_type), normalized_name in zip(columns, normalized):
                    # Old imports used bigint coordinates; current COPY uses doubles.
                    if normalized_name in ("x_mp", "y_mp"):
                        data_type = "double precision"
                    if normalized_name in types and types[normalized_name] != data_type:
                        raise ValueError(f"Incompatible Census types for {normalized_name}")
                    types[normalized_name] = data_type

            definitions = ", ".join(f"{_quote(c)} {t}" for c, t in types.items())
            db.execute_query(
                f"CREATE TABLE IF NOT EXISTS {target} ({definitions}, "
                "resolution text NOT NULL CHECK (resolution IN ('100m', '1km', '10km')));"
            )
            existing = dict(_columns(db, schema, target_name))
            for column, data_type in types.items():
                if column not in existing:
                    db.execute_query(f"ALTER TABLE {target} ADD COLUMN {_quote(column)} {data_type};")
                    existing[column] = data_type
                elif existing[column] != data_type:
                    raise ValueError(f"Incompatible Census target type for {column}")

            for resolution, name in sources.items():
                columns = source_columns[resolution]
                names = [_normalized(c, resolution) for c, _ in columns]
                values = [
                    f"CAST({_quote(c)} AS double precision)" if n in ("x_mp", "y_mp") else _quote(c)
                    for (c, _), n in zip(columns, names)
                ]
                db.execute_query(f"DELETE FROM {target} WHERE resolution = %s;", (resolution,))
                db.execute_query(
                    f"INSERT INTO {target} ({', '.join(_quote(c) for c in names)}, resolution) "
                    f"SELECT {', '.join(values)}, %s FROM {_table(schema, name)};",
                    (resolution,),
                )

            db.execute_query(
                f"CREATE INDEX IF NOT EXISTS {_quote(target_name + '_geom_gix')} ON {target} USING GIST (geom);"
            )
            db.execute_query(
                f"CREATE INDEX IF NOT EXISTS {_quote(target_name + '_mp_idx')} "
                f"ON {target} (resolution, x_mp, y_mp);"
            )
            for resolution in RESOLUTIONS:
                name = f"{prefix}_{year}_{resolution}_{category}"
                view = _table(schema, name)
                if resolution in legacy_tables:
                    # RESTRICT intentionally stops migration if e.g. #67 views depend on it.
                    db.execute_query(f"DROP TABLE {view} RESTRICT;")
                columns = view_columns.get(resolution, source_columns.get(resolution))
                if columns is None:
                    columns = [
                        (f"{c}_{resolution}" if c in GRID_COLUMNS else c, t)
                        for c, t in types.items()
                    ]
                projection = []
                for column, data_type in columns:
                    normalized = _normalized(column, resolution)
                    expression = _quote(normalized)
                    if existing[normalized] != data_type:
                        expression = f"CAST({expression} AS {data_type})"
                    projection.append(f"{expression} AS {_quote(column)}")
                db.execute_query(
                    f"CREATE OR REPLACE VIEW {view} AS SELECT {', '.join(projection)} "
                    f"FROM {target} WHERE resolution = '{resolution}';"
                )
                for role, grantable in select_grants.get(resolution, []):
                    grantee = "PUBLIC" if role == "PUBLIC" else _quote(role)
                    option = " WITH GRANT OPTION" if grantable else ""
                    db.execute_query(f"GRANT SELECT ON {view} TO {grantee}{option};")
            db.execute_query(f"ANALYZE {target};")
            db.conn.commit()
        except Exception:
            db.conn.rollback()
            raise

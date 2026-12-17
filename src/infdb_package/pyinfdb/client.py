import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd
import psycopg2
import sqlalchemy
from psycopg2 import OperationalError

from .config import InfdbConfig
from .provider_resolver import resolve_providers
from .redaction import mask_db_params, redact

# ============================== Constants ==============================
# Pin the driver explicitly: SQLAlchemy 2.x may otherwise select psycopg3,
# while InfDB's COPY helpers use the psycopg2 cursor API.
DB_DRIVER: str = "postgresql+psycopg2"


# ============================== Types ==================================

Row = Tuple[Any, ...]
ParamsTuple = Optional[Tuple[Any, ...]]
DBParams = Dict[str, Any]


class InfdbClient:
    """Thin Postgres client backed by psycopg2 with a SQLAlchemy engine helper."""

    def __init__(self, infdb_config: InfdbConfig, log: logging.Logger, db_name: str = "postgres") -> None:
        """Initializes the client and opens a connection.

        Args:
            infdb_config: Configuration provider for database parameters.
            log: Logger instance to use for diagnostics.
            db_name: Database name to connect to (defaults to "postgres").

        Raises:
            OperationalError: If the connection cannot be established.
        """
        self.log = log
        self.db_params: DBParams = infdb_config.get_db_parameters()
        try:
            self.conn = psycopg2.connect(
                host=self.db_params.get("host"),
                port=self.db_params.get("exposed_port"),
                database=self.db_params.get("db"),
                user=self.db_params.get("user"),
                password=self.db_params.get("password"),
            )
            self.conn.autocommit = True
            self.cur = self.conn.cursor()
        except OperationalError as err:
            self.log.warning(
                "Connecting to %s was not successful. Ensure SSH/port mapping is established.",
                mask_db_params(self.db_params),
            )
            raise err
        self.log.debug("InfdbClient connected to %s", mask_db_params(self.db_params))

    # -------------------------- Context Manager --------------------------

    def __enter__(self) -> "InfdbClient":
        """Enters the context manager (returns self)."""
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        """Exits the context manager and closes resources."""
        self.close()

    # -------------------------- Lifecycle --------------------------------

    def close(self) -> None:
        """Closes the cursor and connection, ignoring close-time exceptions."""
        try:
            if getattr(self, "cur", None):
                self.cur.close()
            if getattr(self, "conn", None):
                self.conn.close()
        except Exception as exc:
            # Intentionally swallow exceptions on cleanup to preserve current behavior.
            self.log.exception("Exception occurred during close(): %s", exc)

    def __del__(self) -> None:
        """Performs best-effort resource cleanup on GC."""
        self.close()

    def __str__(self) -> str:  # pragma: no cover - human-readable aid
        """Returns a human-readable description of the client."""
        return f"InfdbClient connected to {mask_db_params(self.db_params)}"

    @staticmethod
    def _quote_identifier(identifier: str) -> str:
        return '"' + str(identifier).replace('"', '""') + '"'

    def resolve_relation_schemas(self, relation_names: List[str], schemas: List[str]) -> Dict[str, str]:
        """Resolve relations to the first available schema in priority order."""
        relation_names = list(dict.fromkeys(relation_names))
        schemas = list(dict.fromkeys(schemas))
        if not relation_names:
            return {}
        if not schemas:
            raise ValueError("At least one input schema is required")

        schema_placeholders = ", ".join(["%s"] * len(schemas))
        relation_placeholders = ", ".join(["%s"] * len(relation_names))
        query = f"""
            SELECT n.nspname, c.relname
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname IN ({schema_placeholders})
              AND c.relname IN ({relation_placeholders})
              AND c.relkind IN ('r', 'p', 'v', 'm', 'f');
        """
        rows = self.execute_query(query, tuple(schemas) + tuple(relation_names))
        available = {(schema, relation) for schema, relation in rows}

        resolved = {}
        missing = []
        for relation in relation_names:
            for schema in schemas:
                if (schema, relation) in available:
                    resolved[relation] = schema
                    break
            else:
                missing.append(relation)

        if missing:
            raise RuntimeError(
                "Required input relation(s) are unavailable in the configured schemas: " + ", ".join(missing)
            )
        return resolved

    def resolve_providers(self, relation_name: str, scope: Optional[Dict[str, Any]], candidate_schemas: List[str]):
        """Resolve provider selection for a logical relation within a requested scope.

        Delegates to pyinfdb.provider_resolver.resolve_providers and passes this
        client so the resolver can run lightweight coverage probes using
        execute_query().
        """
        return resolve_providers(relation_name, scope, candidate_schemas, self)

    @staticmethod
    def _replace_relation_marker(sql: str, marker: str, relation: str, replacement: str) -> str:
        """Replace exact `marker.relation` references without matching longer relation prefixes."""
        pattern = re.compile(re.escape(f"{marker}.{relation}") + r"(?![A-Za-z0-9_])")
        return pattern.sub(lambda _: replacement, sql)

    def format_sql(self, sql: str, format_params: Optional[Dict[str, Any]] = None) -> str:
        """Fills the placeholders of ``sql`` like ``execute_sql_files`` does, incl. the schemas of all providers."""
        return self._format_sql(sql, format_params)

    def _format_sql(self, sql: str, format_params: Optional[Dict[str, Any]] = None) -> str:
        params = dict(format_params or {})
        input_schemas = params.pop("input_schemas", None)
        if isinstance(input_schemas, str):
            input_schemas = [input_schemas]

        input_schema_marker: Optional[str] = None
        if input_schemas:
            input_schema_marker = "__infdb_input_schema__"
            params["input_schema"] = input_schema_marker

        sql = sql.format(**params)
        if not input_schemas or input_schema_marker is None:
            return sql

        pattern = re.compile(re.escape(input_schema_marker) + r"\.([A-Za-z_][A-Za-z0-9_]*)")
        relations = sorted(set(pattern.findall(sql)))

        # Build scope from known format params (prefer explicit 'scope')
        scope = params.get("scope")
        if not scope:
            ags_val: Any = params.get("ags") or params.get("list_gemeindeschluessel")
            if ags_val:
                if isinstance(ags_val, str):
                    ags_list = [ags_val]
                else:
                    ags_list = list(ags_val)
                scope = {"ags": ags_list}

        # If no scope or resolver cannot run, fall back to legacy schema-resolution
        if not scope:
            resolved = self.resolve_relation_schemas(relations, input_schemas)
            for relation, schema in resolved.items():
                target = f"{self._quote_identifier(schema)}.{self._quote_identifier(relation)}"
                sql = self._replace_relation_marker(sql, input_schema_marker, relation, target)
            return sql

        # Scoped resolution per relation
        for relation in relations:
            plan = None
            try:
                plan = self.resolve_providers(relation, scope, input_schemas)
            except Exception:
                plan = None

            if not plan or plan.get("mode") == "legacy":
                # Fallback to simple resolution
                try:
                    resolved = self.resolve_relation_schemas([relation], input_schemas)
                    resolved_schema = resolved.get(relation)
                    if resolved_schema:
                        target = f"{self._quote_identifier(resolved_schema)}.{self._quote_identifier(relation)}"
                        sql = self._replace_relation_marker(sql, input_schema_marker, relation, target)
                except Exception:
                    # leave untouched if resolution fails
                    continue
                continue

            mode = plan.get("mode")
            if mode == "single":
                # single schema covers all requested AGS
                decisions = plan.get("decisions") or []
                single_schema = decisions[0].get("schema") if decisions else None
                if single_schema:
                    target = f"{self._quote_identifier(single_schema)}.{self._quote_identifier(relation)}"
                    sql = self._replace_relation_marker(sql, input_schema_marker, relation, target)
                continue

            # combined or partial coverage: build UNION of per-schema filtered selects
            per_ags = plan.get("per_ags") or {}
            ags_columns = plan.get("ags_columns") or {}

            uncovered = sorted(a for a, sch in per_ags.items() if not sch)
            if uncovered:
                self.log.warning(
                    "No input schema of %s provides %s for AGS %s",
                    input_schemas,
                    relation,
                    ", ".join(uncovered),
                )

            per_schema_ags: Dict[str, List[Any]] = {}
            for sch in input_schemas:
                for ags_item, chosen in per_ags.items():
                    if chosen == sch:
                        per_schema_ags.setdefault(sch, []).append(ags_item)

            parts = []
            unfiltered_schema = None
            for sch in input_schemas:
                ags_for_sch = per_schema_ags.get(sch)
                if not ags_for_sch:
                    continue
                # Relations without an AGS column cannot be filtered per provider, and
                # a UNION of unfiltered relations would duplicate rows.
                ags_col = ags_columns.get(sch)
                if not ags_col:
                    unfiltered_schema = max(per_schema_ags, key=lambda s: len(per_schema_ags[s]))
                    break
                # quote AGS literals
                quoted_vals = ", ".join(f"'{str(a).replace(chr(39), chr(39) * 2)}'" for a in ags_for_sch)
                part = (
                    f"(SELECT * FROM {self._quote_identifier(sch)}.{self._quote_identifier(relation)} "
                    f"WHERE {self._quote_identifier(ags_col)} IN ({quoted_vals}))"
                )
                parts.append(part)

            if unfiltered_schema:
                target = f"{self._quote_identifier(unfiltered_schema)}.{self._quote_identifier(relation)}"
                sql = self._replace_relation_marker(sql, input_schema_marker, relation, target)
                continue

            # If no parts constructed, try including any provider that has coverage (decisions)
            if not parts:
                decisions = plan.get("decisions") or []
                for d in decisions:
                    sch = d.get("schema")
                    covers = d.get("covers") or set()
                    if sch and covers:
                        part = f"(SELECT * FROM {self._quote_identifier(sch)}.{self._quote_identifier(relation)})"
                        parts.append(part)

            if parts:
                union_sql = " UNION ALL ".join(parts)
                replacement = f"({union_sql})"
                sql = self._replace_relation_marker(sql, input_schema_marker, relation, replacement)
            else:
                # as last resort, leave placeholder or fall back to first available schema
                try:
                    resolved = self.resolve_relation_schemas([relation], input_schemas)
                    fallback_schema = resolved.get(relation)
                    if fallback_schema:
                        target = f"{self._quote_identifier(fallback_schema)}.{self._quote_identifier(relation)}"
                        sql = self._replace_relation_marker(sql, input_schema_marker, relation, target)
                except Exception:
                    continue
        return sql

    # --------------------------- Operations ------------------------------

    def execute_query(self, query: str, params: ParamsTuple = None, *, log_query: bool = True) -> List[Row]:
        """Executes SQL and returns fetched rows; returns [] for non-SELECT statements.

        Args:
            query: SQL query to execute.
            params: Optional positional parameters for the query.
            log_query: Set to False for statements embedding credentials so the raw SQL is not logged at DEBUG.

        Returns:
            A list of rows for SELECT-like statements; empty list for statements without a result set.
        """
        self.cur.execute(query, params)
        if log_query:
            if self.log.isEnabledFor(logging.DEBUG):
                db_params = getattr(self, "db_params", None) or {}
                secrets = [str(db_params["password"])] if db_params.get("password") else None
                safe_query = redact(query, secrets)
                if params is None:
                    self.log.debug("Executed query: %s", safe_query)
                else:
                    param_count = len(params) if isinstance(params, (dict, list, tuple)) else 1
                    self.log.debug(
                        "Executed query: %s with %d param(s) (values suppressed: ***)", safe_query, param_count
                    )
        else:
            self.log.debug("Executed sensitive SQL statement (query text suppressed)")
        if self.cur.description is None:
            return []
        return self.cur.fetchall()

    def execute_sql_files(
        self,
        sql_dir: str,
        file_list: Optional[Sequence[str]] = None,
        format_params: Optional[Dict[str, Any]] = None,
    ):
        """Executes a set of .sql files in lexicographic order by default.

        Args:
            sql_dir: Directory containing SQL files.
            file_list: Optional explicit list of filenames to execute (in given order).
            format_params: Optional dict for Python str.format substitutions.

        Raises:
            FileNotFoundError: If the directory or a specified file does not exist.
            Exception: Re-raises any execution error after rolling back.
        """
        if not os.path.isdir(sql_dir):
            raise FileNotFoundError(f"SQL directory not found: {sql_dir}")

        files_to_run: Sequence[str]
        if file_list is None:
            files_to_run = sorted(f for f in os.listdir(sql_dir) if f.endswith(".sql"))
        else:
            files_to_run = file_list

        total_files = len(files_to_run)
        self.log.info("Executing %d SQL file(s)", total_files)

        for file_name in files_to_run:
            path = os.path.join(sql_dir, file_name)
            if not os.path.isfile(path):
                raise FileNotFoundError(f"SQL file not found: {path}")

            self.log.info("Executing SQL file: %s", path)
            started_at = time.time()
            try:
                with open(path, "r", encoding="utf-8") as f:
                    sql_content = f.read()

                if not sql_content.strip():
                    self.log.warning("File %s is empty. Skipping.", file_name)
                    continue

                sql_content = self._format_sql(sql_content, format_params)

                self.cur.execute(sql_content)
                self.conn.commit()
                self.log.info("Success: %s (%.2fs)", file_name, time.time() - started_at)
            except Exception as exc:
                self.conn.rollback()
                self.log.error("Failed: %s (%s)", file_name, exc)
                raise

    def execute_sql_file(self, file_path: str, format_params: Optional[Dict[str, Any]] = None) -> None:
        """Executes a single SQL file by delegating to execute_sql_files.

        Args:
            file_path: Absolute or relative path to the SQL file.
            format_params: Optional dict for Python str.format substitutions.
        """
        self.execute_sql_files(
            os.path.dirname(file_path),
            [os.path.basename(file_path)],
            format_params=format_params,
        )

    def get_db_engine(self) -> sqlalchemy.Engine:
        """Creates and returns a SQLAlchemy engine for the target DB.

        Returns:
            A SQLAlchemy Engine connected to the configured database.
        """
        # URL.create escapes special characters in user and password (@, :, /, #).
        db_url = sqlalchemy.URL.create(
            DB_DRIVER,
            username=self.db_params.get("user"),
            password=self.db_params.get("password"),
            host=self.db_params.get("host"),
            port=self.db_params.get("exposed_port"),
            database=self.db_params.get("db"),
        )
        return sqlalchemy.create_engine(db_url)

    def get_db_params(self) -> DBParams:
        """Returns a shallow copy of the resolved DB parameters.

        Returns:
            A dictionary of database parameters.
        """
        return dict(self.db_params)

    def get_pandas(self, sql: str, format_params: Optional[Dict[str, Any]] = None) -> Any:
        """Helper method to read SQL query results into a pandas DataFrame."""
        sql = self._format_sql(sql, format_params)
        return pd.read_sql(sql, self.get_db_engine())

    def get_pandas_sqlfile(self, path: str, format_params: Optional[Dict[str, Any]] = None) -> Any:
        """Helper method to read SQL query files results into a pandas DataFrame."""
        with open(path, "r", encoding="utf-8") as file:
            sql_content = file.read()

        return self.get_pandas(sql_content, format_params=format_params)

"""Persistent identifiers for InfDB source import runs."""

from __future__ import annotations

import os
import uuid

from pyinfdb import InfDB


def begin_import_run(infdb: InfDB) -> str:
    """Create a durable revision record before imported data is changed."""
    import_run_id = str(uuid.uuid4())
    importer_commit = os.getenv("INFDB_IMPORT_GIT_COMMIT")
    with infdb.connect() as db:
        db.execute_query("CREATE SCHEMA IF NOT EXISTS infdb_metadata;")
        db.execute_query("""
            CREATE TABLE IF NOT EXISTS infdb_metadata.import_runs (
                import_run_id uuid PRIMARY KEY,
                started_at timestamptz NOT NULL DEFAULT now(),
                finished_at timestamptz,
                status text NOT NULL CHECK (status IN ('running', 'succeeded', 'failed')),
                importer_commit text,
                error text
            );
        """)
        db.execute_query(
            "INSERT INTO infdb_metadata.import_runs "
            "(import_run_id, status, importer_commit) VALUES (%s, 'running', %s);",
            (import_run_id, importer_commit),
        )
    return import_run_id


def finish_import_run(
    infdb: InfDB, import_run_id: str, status: str, error: str | None = None
) -> None:
    if status not in {"succeeded", "failed"}:
        raise ValueError("An import run can only finish as succeeded or failed")
    with infdb.connect() as db:
        db.execute_query(
            "UPDATE infdb_metadata.import_runs "
            "SET status=%s, finished_at=now(), error=%s WHERE import_run_id=%s;",
            (status, error, import_run_id),
        )

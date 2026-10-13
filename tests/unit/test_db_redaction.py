"""Credential regression tests with real client imports and transport doubles."""

import io
import logging
import traceback
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import psycopg2
import pytest
import sqlalchemy
from pyinfdb.client import InfdbClient
from pyinfdb.logger import InfdbLogger


@pytest.fixture
def db_params():
    return {
        "host": "db.example",
        "exposed_port": "5432",
        "db": "fixture_db",
        "user": "fixture_user",
        "password": "B01-fixture-only:p@ss 'word\\end",
    }


@pytest.fixture
def log():
    logger = logging.Logger("db-redaction-test", logging.DEBUG)
    stream = io.StringIO()
    logger.addHandler(logging.StreamHandler(stream))
    return logger, stream


@pytest.fixture
def client(monkeypatch, db_params, log):
    conn = Mock()
    conn.cursor.return_value.description = None
    connect = Mock(return_value=conn)
    monkeypatch.setattr("pyinfdb.client.psycopg2.connect", connect)
    config = SimpleNamespace(get_db_parameters=lambda: db_params)
    with InfdbClient(config, log[0]) as db:
        yield db, connect


def test_connection_failure_does_not_log_password(monkeypatch, db_params, log):
    # This assertion reproduces B01 even when the driver's message is harmless.
    connect = Mock(side_effect=psycopg2.OperationalError("connection refused"))
    monkeypatch.setattr("pyinfdb.client.psycopg2.connect", connect)
    with pytest.raises(psycopg2.OperationalError):
        InfdbClient(SimpleNamespace(get_db_parameters=lambda: db_params), log[0])
    output = log[1].getvalue()
    assert db_params["password"] not in output
    assert repr(db_params["password"])[1:-1] not in output
    assert "db.example" in output
    assert "***" in output
    assert connect.call_args.kwargs["password"] == db_params["password"]


def test_connection_debug_and_str_are_safe(client, db_params, log):
    db, connect = client
    assert db_params["password"] not in log[1].getvalue()
    assert repr(db_params["password"])[1:-1] not in log[1].getvalue()
    assert repr(db_params["password"])[1:-1] not in str(db)
    assert "db.example" in str(db)
    assert db.get_db_params() == db_params
    assert connect.call_args.kwargs["password"] == db_params["password"]


def test_engine_url_is_safe_and_keeps_special_password(client, db_params, monkeypatch):
    db, _ = client
    create_engine = Mock()
    monkeypatch.setattr("pyinfdb.client.sqlalchemy.create_engine", create_engine)
    db.get_db_engine()
    url = create_engine.call_args.args[0]
    assert isinstance(url, sqlalchemy.engine.URL)
    assert url.password == db_params["password"]
    assert url.host == db_params["host"]
    assert db_params["password"] not in str(url)
    assert "***" in str(url)


def test_driver_exception_and_cause_are_safe(monkeypatch, db_params, log):
    password = db_params["password"]

    def fail(**kwargs):
        try:
            raise ValueError(f"driver cause: {password}")
        except ValueError as cause:
            raise psycopg2.OperationalError(f"driver rejected {password}") from cause

    monkeypatch.setattr("pyinfdb.client.psycopg2.connect", fail)
    with pytest.raises(psycopg2.OperationalError) as caught:
        InfdbClient(SimpleNamespace(get_db_parameters=lambda: db_params), log[0])
    assert password not in str(caught.value)
    assert password not in "".join(traceback.format_exception(caught.value))
    assert "driver rejected" in str(caught.value)


def test_fdw_sql_and_query_params_are_safe(client, db_params, log):
    db, _ = client
    remote_password = "remote'fixture-secret"
    sql = "CREATE USER MAPPING FOR CURRENT_USER SERVER remote OPTIONS (password '%s');" % (
        remote_password.replace("'", "''"),
    )
    db.execute_query(sql, (db_params["password"],))
    db.cur.execute.assert_called_with(sql, (db_params["password"],))
    output = log[1].getvalue()
    assert remote_password.replace("'", "''") not in output
    assert repr(db_params["password"])[1:-1] not in output
    assert "CREATE USER MAPPING" in output


@pytest.mark.parametrize("operation", ["query", "sqlfile", "pandas", "engine", "close"])
def test_client_error_paths(client, db_params, log, tmp_path, monkeypatch, operation):
    db, _ = client
    password = db_params["password"]
    error = psycopg2.OperationalError(f"driver diagnostic: {password}")
    if operation == "close":
        db.cur.close.side_effect = error
        db.close()
    else:
        if operation == "query":
            db.cur.execute.side_effect = error

            def action():
                return db.execute_query("SELECT 1")
        elif operation == "sqlfile":
            db.cur.execute.side_effect = error
            path = tmp_path / "query.sql"
            path.write_text("SELECT 1", encoding="utf-8")

            def action():
                return db.execute_sql_file(str(path))
        elif operation == "pandas":
            # SQLAlchemy's exception renders statement/params/orig separately.
            error = sqlalchemy.exc.StatementError("query failed", "SELECT %s", (password,), error)
            monkeypatch.setattr(db, "get_db_engine", Mock(return_value=object()))
            monkeypatch.setattr("pyinfdb.client.pd.read_sql", Mock(side_effect=error))

            def action():
                return db.get_pandas("SELECT 1")
        else:
            monkeypatch.setattr("pyinfdb.client.sqlalchemy.create_engine", Mock(side_effect=error))
            action = db.get_db_engine
        with pytest.raises(type(error)) as caught:
            action()
        assert password not in str(caught.value)
        assert repr(password)[1:-1] not in str(caught.value)
        if operation == "sqlfile":
            db.conn.rollback.assert_called_once()
    assert password not in log[1].getvalue()
    assert repr(password)[1:-1] not in log[1].getvalue()


@pytest.mark.parametrize(
    "message",
    [
        "postgresql://user:fixture-secret@db.example:5432/db",
        "postgresql+psycopg2://user:fixture-secret@db.example/db",
        "host=db.example password='fixture-secret' dbname=db",
        'host=db.example password="fixture-secret" dbname=db',
        "PGPASSWORD=fixture-secret pg_dump -h db.example",
        "POSTGRES_PASSWORD=fixture-secret",
        "OPTIONS (password 'fixture-secret')",
        "{'password': 'fixture-secret', 'host': 'db.example'}",
    ],
)
def test_database_text_formats(message):
    from pyinfdb.redaction import redact_db_text

    assert "fixture-secret" not in redact_db_text(message)
    assert "***" in redact_db_text(message)


def test_known_password_encodings_and_structured_copy(db_params):
    from pyinfdb.redaction import redact_db_details, redact_db_text

    password = db_params["password"]
    for encoded in (password, repr(password)[1:-1], quote(password, safe=""), password.replace("'", "''")):
        assert encoded not in redact_db_text(f"driver echoed {encoded}", (password,))
    assert redact_db_details(db_params)["password"] == "***"
    assert db_params["password"] == password
    assert redact_db_details(["citydb", "import", "-p", password, "-P", "5432"])[3] == "***"
    assert redact_db_details(["psql", "-p", "5432"])[2] == "5432"


def test_worker_queue_console_file_and_traceback_are_safe(tmp_path, capsys):
    path = tmp_path / "infdb.log"
    logger = InfdbLogger(str(path), level="DEBUG")
    worker = logger.setup_worker_logger()
    try:
        logger.root_logger.info("postgresql://user:root-fixture-secret@db.example/db")
        # A propagated child record bypasses filters on the parent logger.
        logging.getLogger("infdb.child").info("password=child-fixture-secret")
        try:
            raise psycopg2.OperationalError("password=worker-fixture-secret host=db.example")
        except psycopg2.OperationalError:
            worker.exception("worker connection failed")
    finally:
        logger.stop()
        for handler in logger.root_logger.handlers[:]:
            logger.root_logger.removeHandler(handler)
            handler.close()
        worker.handlers.clear()
        logger.log_queue.close()
        logger.log_queue.join_thread()
    for output in (path.read_text(encoding="utf-8"), capsys.readouterr().out):
        assert "root-fixture-secret" not in output
        assert "child-fixture-secret" not in output
        assert "worker-fixture-secret" not in output
        assert "worker connection failed" in output
        assert "OperationalError" in output
        assert "db.example" in output


@pytest.mark.parametrize("register_on_worker", [False, True])
def test_known_client_password_is_safe_in_child_handlers_and_queue(
    tmp_path,
    capsys,
    monkeypatch,
    db_params,
    register_on_worker,
):
    path = tmp_path / "child.log"
    names = ("infdb", "infdb.worker", "infdb.child", "infdb.worker.child")
    logs = [logging.getLogger(name) for name in names]
    states = [(log.handlers[:], log.filters[:], log.level, log.propagate) for log in logs]
    # Isolate process-global logging state, including filters with known values.
    for log in logs:
        log.handlers.clear()
        log.filters.clear()
        log.setLevel(logging.NOTSET)
        log.propagate = True
    logger = InfdbLogger(str(path), level="DEBUG")
    monkeypatch.setattr("pyinfdb.client.psycopg2.connect", Mock(return_value=Mock()))
    config = SimpleNamespace(get_db_parameters=lambda: db_params)
    db = None
    queued = []
    try:
        if not register_on_worker:
            db = InfdbClient(config, logger.root_logger)
        worker = logger.setup_worker_logger()
        queue_handler = worker.handlers[0]
        enqueue = queue_handler.enqueue

        def capture_before_queue(record):
            queued.append(record.getMessage())
            enqueue(record)

        monkeypatch.setattr(queue_handler, "enqueue", capture_before_queue)
        if register_on_worker:
            db = InfdbClient(config, worker)
        logs[2].info("root child driver echoed %s", db_params["password"])
        logs[3].info("worker child driver echoed %s", db_params["password"])
    finally:
        if db is not None:
            db.close()
        logger.stop()
        for handler in logger.root_logger.handlers:
            handler.close()
        logger.log_queue.close()
        logger.log_queue.join_thread()
        for log, (handlers, filters, level, propagate) in zip(logs, states, strict=True):
            log.handlers[:] = handlers
            log.filters[:] = filters
            log.setLevel(level)
            log.propagate = propagate
    for output in (path.read_text(encoding="utf-8"), capsys.readouterr().out):
        assert db_params["password"] not in output
        assert "root child driver echoed ***" in output
        assert "worker child driver echoed ***" in output
    assert "worker child driver echoed ***" in queued
    assert all(db_params["password"] not in message for message in queued)

"""Redact database credentials at diagnostic boundaries, never at transport."""

import logging
import re
import shlex
import traceback
from contextlib import contextmanager
from urllib.parse import quote, quote_plus, unquote

REDACTED = "***"
_PASSWORD_KEY = re.compile(r"(?:^|_)(?:password|passwd|pwd)$", re.IGNORECASE)
_DB_URL = re.compile(r"(postgres(?:ql)?(?:\+[\w]+)?://[^\s/:]+:)([^\s]*)(@)", re.IGNORECASE)
_PASSWORD_VALUE = re.compile(
    r"(\b(?:[\w]*password|passwd|pwd)\b['\"]?\s*(?:=|:)?\s*)"
    r"('(?:''|\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[^\s,;)\]}]+)",
    re.IGNORECASE,
)


def redact_db_text(value, passwords=()):
    """Mask PostgreSQL URLs, password fields and supplied passwords in text."""
    text = str(value)
    # Replace known values first: passwords may contain delimiters or be quoted
    # differently by Python, SQL, libpq, the shell or a URL encoder.
    variants = set()
    for password in passwords:
        if password:
            password = str(password)
            variants.update(
                (
                    password,
                    repr(password)[1:-1],
                    password.replace("'", "''"),
                    shlex.quote(password),
                    quote(password, safe=""),
                    quote_plus(password, safe=""),
                )
            )
    for password in sorted(variants, key=len, reverse=True):
        text = text.replace(password, REDACTED)
    text = _DB_URL.sub(lambda match: match[1] + REDACTED + match[3], text)
    return _PASSWORD_VALUE.sub(lambda match: match[1] + REDACTED, text)


def redact_db_details(value, passwords=()):
    """Return a diagnostic copy; retain the caller's connection parameters."""
    if isinstance(value, dict):
        return {
            key: REDACTED if _PASSWORD_KEY.search(str(key)) else redact_db_details(item, passwords)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        items = [redact_db_details(item, passwords) for item in value]
        # citydb uses -p for a password; psql/pg_dump use it for a port.
        if value and str(value[0]).rsplit("/", 1)[-1] == "citydb":
            for index, item in enumerate(value[:-1]):
                if item in ("-p", "--password"):
                    items[index + 1] = REDACTED
        return tuple(items) if isinstance(value, tuple) else items
    if isinstance(value, str):
        return redact_db_text(value, passwords)
    return value


def db_command_passwords(command):
    """Read credentials already present in argv without loading DB config."""
    if isinstance(command, str):
        try:
            command = shlex.split(command)
        except ValueError:
            command = [command]
    passwords = []
    for index, arg in enumerate(command):
        arg = str(arg)
        if arg.startswith(("PGPASSWORD=", "POSTGRES_PASSWORD=")):
            passwords.append(arg.split("=", 1)[1])
        elif arg.startswith("PG:") and " password=" in arg:
            # The importer's GDAL DSN places the password last, including spaces.
            passwords.append(arg.split(" password=", 1)[1])
        elif index and command[0].rsplit("/", 1)[-1] == "citydb" and command[index - 1] in ("-p", "--password"):
            passwords.append(arg)
        for match in _DB_URL.finditer(arg):
            passwords.extend((match[2], unquote(match[2])))
        for match in _PASSWORD_VALUE.finditer(arg):
            passwords.append(match[2].strip("'\"").replace("''", "'"))
    return tuple(passwords)


class _DBLogFilter(logging.Filter):
    def __init__(self, passwords=()):
        super().__init__()
        self.passwords = set(password for password in passwords if password)

    def filter(self, record):
        record.msg = redact_db_text(record.getMessage(), self.passwords)
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_db_text("".join(traceback.format_exception(*record.exc_info)), self.passwords)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_db_text(record.exc_text, self.passwords)
        return True


def add_db_log_filter(log, passwords=(), *, shared_filter=None):
    """Share known values with handlers, which also see propagated child records."""
    if shared_filter is None:
        shared_filter = next((item for item in log.filters if isinstance(item, _DBLogFilter)), _DBLogFilter())
    shared_filter.passwords.update(password for password in passwords if password)
    targets = [log] + (log.handlers if isinstance(log, logging.Logger) else [])
    for target in targets:
        for log_filter in target.filters[:]:
            if isinstance(log_filter, _DBLogFilter) and log_filter is not shared_filter:
                shared_filter.passwords.update(log_filter.passwords)
                target.removeFilter(log_filter)
        target.addFilter(shared_filter)
    return shared_filter


@contextmanager
def redact_db_errors(passwords=()):
    """Keep exception types/driver metadata while masking displayed arguments."""
    try:
        yield
    except Exception as exc:
        exc.args = redact_db_details(exc.args, passwords)
        # SQLAlchemy and process errors render attributes beyond Exception.args.
        for name in ("statement", "params", "cmd", "output", "stderr", "filename", "filename2"):
            if hasattr(exc, name):
                setattr(exc, name, redact_db_details(getattr(exc, name), passwords))
        if isinstance(getattr(exc, "orig", None), Exception):
            exc.orig.args = redact_db_details(exc.orig.args, passwords)
        if getattr(exc, "__notes__", None):
            exc.__notes__ = [redact_db_text(note, passwords) for note in exc.__notes__]
        # A driver's cause/context may still contain the original credentials.
        raise exc from None

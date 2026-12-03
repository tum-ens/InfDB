"""Helpers that keep passwords and tokens out of log messages."""

import re
import shlex
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Union

MASK = "***"
SECRET_KEYS = ("password", "access_token", "token")

# user:password@ in connection URIs, password=... in libpq key/value strings,
# and PostgreSQL SQL password literals such as USER MAPPING OPTIONS (password '...') or ALTER ROLE ... PASSWORD '...'.
# The secret stops at "/", so host:port/path@... in plain URLs stays readable; URI passwords are percent-encoded.
_URI_USERINFO = re.compile(r"(?P<scheme>[a-z][a-z0-9+.-]*://)(?P<user>[^:/@\s]*):(?P<secret>[^/@\s]*)@", re.IGNORECASE)
_KEY_VALUE = re.compile(
    r"""\b(?P<key>password|PGPASSWORD)\s*=\s*(?P<secret>'(?:\\.|''|[^'\\])*'|"(?:\\.|""|[^"\\])*"|\S+)""",
    re.IGNORECASE,
)
_SQL_PASSWORD_LITERAL = re.compile(
    r"""(?P<prefix>(?:\b(?:ADD|SET)\s+)?(?:"password"|\bpassword)(?:\s|--[^\n]*\n|/\*.*?\*/)+)"""
    r"""(?:(?:E'(?:''|\\.|[^'\\])*'|'(?:''|[^'])*')(?:(?:[ \t]*--[^\n]*\n|[ \t]*\n)+\s*'(?:''|[^'])*')*"""
    r"""|(?P<dq>\$[a-zA-Z_][a-zA-Z0-9_]*\$|\$\$).*?(?P=dq))""",
    re.IGNORECASE | re.DOTALL,
)


def mask_db_params(params: Mapping[str, Any]) -> Dict[str, Any]:
    """Returns a copy of the parameters with secret values replaced by a mask."""
    return {key: (MASK if key.lower() in SECRET_KEYS and value else value) for key, value in params.items()}


def redact_command(cmd: Union[str, Sequence[object]], secrets: Optional[Iterable[Optional[str]]] = None) -> str:
    """Returns a loggable command line; list arguments are redacted before shell quoting can split a secret."""
    if isinstance(cmd, str):
        return redact(cmd, secrets)
    secret_list = list(secrets or ())
    return shlex.join(redact(arg, secret_list) for arg in cmd)


def redact(text: object, secrets: Optional[Iterable[Optional[str]]] = None) -> str:
    """Returns the text with URI/key-value/SQL passwords and known secret values masked."""
    result = str(text)
    unique_secrets = sorted({s for s in secrets or () if s}, key=len, reverse=True)
    # Substitute non-keyword secrets before structured patterns so unquoted multi-word passphrases
    # (e.g. "password=alpha bravo") are fully masked before _KEY_VALUE trims only the first token,
    # while deferring short secrets that are substrings of "pgpassword" (e.g. "pass") until after
    # structured matching so they cannot break keyword detection ("password 'other'").
    deferred_secrets = []
    for secret in unique_secrets:
        if secret.lower() in "pgpassword":
            deferred_secrets.append(secret)
        else:
            result = result.replace(secret, MASK)
    result = _URI_USERINFO.sub(lambda m: f"{m['scheme']}{m['user']}:{MASK}@", result)
    result = _KEY_VALUE.sub(lambda m: f"{m['key']}={MASK}", result)
    result = _SQL_PASSWORD_LITERAL.sub(lambda m: f"{m['prefix']}'{MASK}'", result)
    for secret in deferred_secrets:
        result = result.replace(secret, MASK)
    return result

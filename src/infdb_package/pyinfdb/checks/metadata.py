"""Discovery and header parsing for data-quality check files.

A check is a ``.sql`` file whose leading ``-- key: value`` comment lines declare
its metadata. This module is the single source of truth for both the runner
(``runner.py``) and the documentation generator (``docs.py``), so
the check definition and its documentation never drift apart.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, List

_SEVERITIES = {"warn", "error"}

# Recognised header keys and their defaults. Unknown keys are ignored.
_DEFAULTS: Dict[str, str] = {
    "name": "",
    "tool": "",
    "severity": "warn",
    "description": "",
    "threshold": "0",
    "owner": "",
}


@dataclass
class Check:
    """A single data-quality check parsed from a ``.sql`` file."""

    name: str
    tool: str
    severity: str
    description: str
    threshold: Decimal  # allowed share of violations in percent
    owner: str
    sql: str
    file_name: str

    @property
    def is_error(self) -> bool:
        """Whether a violation of this check should be treated as an error."""
        return self.severity.strip().lower() == "error"


def _parse_header(sql_text: str) -> Dict[str, str]:
    """Extracts ``-- key: value`` metadata from the top of a check file.

    Parsing stops at the first line that is neither a comment nor blank, so
    only the leading header block is considered.
    """
    meta = dict(_DEFAULTS)
    for line in sql_text.splitlines():
        stripped = line.strip()
        if stripped == "":
            continue
        if not stripped.startswith("--"):
            break
        body = stripped[2:].strip()
        if ":" not in body:
            continue
        key, _, value = body.partition(":")
        key = key.strip().lower()
        if key in meta:
            meta[key] = value.strip()
    return meta


def _parse_threshold(raw: str, file_name: str) -> Decimal:
    """Reads the allowed share of violations in percent, a number from 0 to 100 (e.g. ``10`` or ``0.2``).

    Anything else raises, so a typo cannot silently change how strict a check is.
    """
    if not re.fullmatch(r"\d+(\.\d+)?", raw) or Decimal(raw) > 100:
        raise ValueError(f"{file_name}: threshold must be a number from 0 to 100 (percent), got {raw!r}")
    return Decimal(raw)


def load_checks(sql_dir: str) -> List[Check]:
    """Loads and parses every check in ``sql_dir``, sorted by file name.

    Raises ``FileNotFoundError`` when ``sql_dir`` does not exist, so a wrong path
    is never mistaken for "no violations".
    """
    checks: List[Check] = []
    for file_name in sorted(f for f in os.listdir(sql_dir) if f.endswith(".sql") and not f.endswith("_template.sql")):
        path = os.path.join(sql_dir, file_name)
        with open(path, "r", encoding="utf-8") as handle:
            sql_text = handle.read()

        meta = _parse_header(sql_text)
        threshold = _parse_threshold(meta["threshold"], file_name)
        severity = meta["severity"].strip().lower()
        if severity not in _SEVERITIES:
            raise ValueError(f"{file_name}: severity must be one of {sorted(_SEVERITIES)}, got {meta['severity']!r}")

        checks.append(
            Check(
                name=meta["name"] or os.path.splitext(file_name)[0],
                tool=meta["tool"],
                severity=severity,
                description=meta["description"],
                threshold=threshold,
                owner=meta["owner"],
                sql=sql_text,
                file_name=file_name,
            )
        )
    return checks

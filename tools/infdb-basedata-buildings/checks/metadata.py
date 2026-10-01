"""Discovery and header parsing for data-quality check files.

A check is a ``.sql`` file whose leading ``-- key: value`` comment lines declare
its metadata. This module is the single source of truth for both the runner
(``run_checks.py``) and the documentation generator (``gen_check_docs.py``), so
the check definition and its documentation never drift apart.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List

# Directory holding the check SQL files, relative to this module.
SQL_DIR = os.path.join(os.path.dirname(__file__), "sql")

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
    threshold: int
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


def load_checks(sql_dir: str = SQL_DIR) -> List[Check]:
    """Loads and parses every check in ``sql_dir``, sorted by file name."""
    if not os.path.isdir(sql_dir):
        return []

    checks: List[Check] = []
    for file_name in sorted(
        f for f in os.listdir(sql_dir)
        if f.endswith(".sql") and not f.endswith("_template.sql")
    ):
        path = os.path.join(sql_dir, file_name)
        with open(path, "r", encoding="utf-8") as handle:
            sql_text = handle.read()

        meta = _parse_header(sql_text)
        try:
            threshold = int(meta["threshold"])
        except (TypeError, ValueError):
            threshold = 0

        checks.append(
            Check(
                name=meta["name"] or os.path.splitext(file_name)[0],
                tool=meta["tool"],
                severity=meta["severity"],
                description=meta["description"],
                threshold=threshold,
                owner=meta["owner"],
                sql=sql_text,
                file_name=file_name,
            )
        )
    return checks

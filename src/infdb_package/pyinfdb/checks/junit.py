"""Write the outcome of a check run as a JUnit XML report, so CI can display it.

JUnit knows no "warning" state: a flagged ``warn`` check is written as a failure
too and is told apart by the ``[warn]`` prefix of its name. The report never
decides whether a CI job fails; that is left to the exit code of the tool.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from typing import List, Optional, Sequence, Tuple

from .metadata import Check

# Characters XML 1.0 cannot hold; database error messages may contain them.
_ILLEGAL_XML = re.compile("[^\\x09\\x0a\\x0d\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")


def _clean(text: str) -> str:
    return _ILLEGAL_XML.sub("?", text)


def write_report(
    path: str,
    suite: str,
    outcomes: Sequence[Tuple[Check, str, bool, Sequence[str]]],
    broken: Optional[Tuple[Check, str]] = None,
) -> None:
    """Writes one test suite to ``path``.

    Args:
        path: Target file; its directory is created if needed.
        suite: Unique suite name, ``<tool>.<ags>``.
        outcomes: ``(check, summary, passed, sample)`` for every check that ran; ``sample`` are the first
            violating rows, written into the body of the failure.
        broken: ``(check, message)`` of the check that could not run, if any.
    """
    cases: List[Check] = [check for check, _, _, _ in outcomes]
    if broken:
        cases.append(broken[0])
    root = ET.Element(
        "testsuite",
        name=f"silent-checks.{suite}",
        tests=str(len(cases)),
        failures=str(sum(not passed for _, _, passed, _ in outcomes)),
        errors="1" if broken else "0",
    )

    def testcase(check: Check) -> ET.Element:
        severity = "error" if check.is_error else "warn"
        return ET.SubElement(root, "testcase", classname=suite, name=f"[{severity}] {check.name}")

    for check, summary, passed, sample in outcomes:
        case = testcase(check)
        if not passed:
            message = f"{summary}: {check.description}"
            failure = ET.SubElement(case, "failure", message=_clean(message))
            failure.text = _clean("\n".join(sample))
    if broken:
        ET.SubElement(testcase(broken[0]), "error", message=_clean(f"check could not run: {broken[1]}"))

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)

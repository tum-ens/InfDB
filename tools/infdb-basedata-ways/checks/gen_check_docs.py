"""Generate the mkdocs page documenting the data-quality checks.

The page is built from the check files themselves, so it always reflects the
current definitions. It documents *what* each check verifies (name, severity,
threshold, description and the SQL) and never contains any run results.

Usage:
    uv run python3 tools/infdb-basedata-ways/checks/gen_check_docs.py
"""

from __future__ import annotations

import os
from typing import List

from metadata import Check, load_checks  # type: ignore[import-not-found]

# tools/<tool>/checks/gen_check_docs.py -> tool directory name and repository root
_TOOL_NAME = os.path.basename(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

# Repository-root-relative output path for the generated page.
_DOC_REL_PATH = os.path.join("docs", "mkdocs", "docs", "tools", _TOOL_NAME, "data-quality-checks.md")


def _render(checks: List[Check]) -> str:
    """Renders the full markdown page for the given checks."""
    lines: List[str] = []
    lines.append("# Data Quality Checks")
    lines.append("")
    lines.append(
        f"This page lists the data-quality checks for the `{_TOOL_NAME}` tool. "
        "Each check is a read-only, AGS-scoped SQL statement that runs after "
        "the tool's pipeline has finished and returns the rows that violate an "
        "expectation. A check passes when the number of returned rows is at "
        "most its `threshold`."
    )
    lines.append("")
    lines.append(
        "The checks run only when the environment variable `SILENT_CHECKS` is `on` "
        "(default `off`); the weekly CI pipeline sets it. A check with severity `warn` "
        "is only logged. If a check with severity `error` is not passed, or a check "
        "cannot be executed, the tool run fails."
    )
    lines.append("")
    lines.append(
        "This page is generated from the check files under `checks/sql`; do "
        "not edit it by hand. Regenerate it with "
        f"`uv run python3 tools/{_TOOL_NAME}/checks/gen_check_docs.py`."
    )
    lines.append("")

    if not checks:
        lines.append("_No checks are currently defined._")
        lines.append("")
        return "\n".join(lines)

    lines.append("## Overview")
    lines.append("")
    lines.append("| Check | Severity | Threshold | Owner | Description |")
    lines.append("|-------|----------|-----------|-------|-------------|")
    for check in checks:
        lines.append(
            f"| `{check.name}` | {check.severity} | {check.threshold} | {check.owner or '—'} | {check.description} |"
        )
    lines.append("")

    for check in checks:
        lines.append(f"## `{check.name}`")
        lines.append("")
        lines.append(f"- **Tool:** `{check.tool}`")
        lines.append(f"- **Severity:** {check.severity}")
        lines.append(f"- **Threshold:** {check.threshold}")
        lines.append(f"- **Owner:** {check.owner or '—'}")
        lines.append(f"- **Source:** `checks/sql/{check.file_name}`")
        lines.append("")
        if check.description:
            lines.append(check.description)
            lines.append("")
        lines.append("```sql")
        lines.append(check.sql.strip())
        lines.append("```")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    checks = load_checks()
    content = _render(checks)

    out_path = os.path.join(_REPO_ROOT, _DOC_REL_PATH)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as handle:
        handle.write(content)

    print(f"Wrote {len(checks)} check(s) to {out_path}")


if __name__ == "__main__":
    main()

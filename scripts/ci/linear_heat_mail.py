#!/usr/bin/env python3
"""Render and optionally send a Linear Heat Density validation email."""

from __future__ import annotations

import argparse
import html
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import Any


def load_report(path: Path) -> dict[str, Any]:
    """Load and minimally validate a JSON validation report."""
    report = json.loads(path.read_text(encoding="utf-8"))
    if report.get("status") not in {"PASS", "FAIL"}:
        raise ValueError("report.status must be PASS or FAIL")
    if not isinstance(report.get("checks", []), list):
        raise ValueError("report.checks must be a list")
    if not isinstance(report.get("sql_results", []), list):
        raise ValueError("report.sql_results must be a list")
    return report


def _text_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No SQL result rows were produced."
    columns = list(rows[0])
    widths = {
        column: max(len(column), *(len(str(row.get(column, ""))) for row in rows))
        for column in columns
    }
    header = " | ".join(column.ljust(widths[column]) for column in columns)
    separator = "-+-".join("-" * widths[column] for column in columns)
    values = [
        " | ".join(str(row.get(column, "")).ljust(widths[column]) for column in columns)
        for row in rows
    ]
    return "\n".join([header, separator, *values])


def render_text(report: dict[str, Any]) -> str:
    """Render a plain-text report suitable for logs and email clients."""
    lines = [
        f"InfDB Weekly Linear Heat Density Validation: {report['status']}",
        "",
        f"Project: {report.get('project', '-')}",
        f"Branch: {report.get('branch', '-')}",
        f"Commit: {report.get('commit', '-')}",
        f"Pipeline: {report.get('pipeline_url', '-')}",
        f"Started: {report.get('started_at', '-')}",
        f"Duration: {report.get('duration', '-')}",
        f"Overall status: {report['status']}",
        "",
        "Technical and domain checks",
    ]
    for check in report.get("checks", []):
        marker = "PASS" if check.get("status") == "PASS" else "FAIL"
        details = check.get("details")
        suffix = f" - {details}" if details else ""
        lines.append(f"[{marker}] {check.get('name', 'Unnamed check')}{suffix}")
    lines.extend(["", "Domain SQL results", _text_table(report.get("sql_results", []))])
    lines.extend(["", "Warnings"])
    warnings = report.get("warnings", [])
    lines.extend(f"- {warning}" for warning in warnings)
    if not warnings:
        lines.append("- None")
    lines.extend(["", "Errors"])
    errors = report.get("errors", [])
    lines.extend(f"- {error}" for error in errors)
    if not errors:
        lines.append("- None")
    lines.extend(["", "Full report", str(report.get("artifact_url", "-"))])
    return "\n".join(lines) + "\n"


def render_html(report: dict[str, Any]) -> str:
    """Render a standalone HTML report with escaped dynamic values."""
    color = "#137333" if report["status"] == "PASS" else "#b3261e"
    checks = "".join(
        "<tr>"
        f"<td>{html.escape(str(check.get('status', 'FAIL')))}</td>"
        f"<td>{html.escape(str(check.get('name', 'Unnamed check')))}</td>"
        f"<td>{html.escape(str(check.get('details', '')))}</td>"
        "</tr>"
        for check in report.get("checks", [])
    )
    rows = report.get("sql_results", [])
    columns = list(rows[0]) if rows else []
    sql_header = "".join(f"<th>{html.escape(str(column))}</th>" for column in columns)
    sql_rows = "".join(
        "<tr>"
        + "".join(f"<td>{html.escape(str(row.get(column, '')))}</td>" for column in columns)
        + "</tr>"
        for row in rows
    )
    if not rows:
        sql_rows = '<tr><td colspan="1">No SQL result rows were produced.</td></tr>'

    pipeline_url = html.escape(str(report.get("pipeline_url", "")), quote=True)
    pipeline_link = f'<a href="{pipeline_url}">{pipeline_url}</a>' if pipeline_url else "-"
    artifact_url = html.escape(str(report.get("artifact_url", "")), quote=True)
    artifact_link = f'<a href="{artifact_url}">{artifact_url}</a>' if artifact_url else "-"
    warnings = report.get("warnings", [])
    warning_items = "".join(f"<li>{html.escape(str(warning))}</li>" for warning in warnings) or "<li>None</li>"
    errors = report.get("errors", [])
    error_items = "".join(f"<li>{html.escape(str(error))}</li>" for error in errors) or "<li>None</li>"
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>InfDB validation</title></head>
<body style="font-family:Arial,sans-serif;color:#202124">
  <h1 style="color:{color}">Linear Heat Density: {html.escape(report['status'])}</h1>
  <p><strong>Project:</strong> {html.escape(str(report.get('project', '-')))}<br>
     <strong>Branch:</strong> {html.escape(str(report.get('branch', '-')))}<br>
     <strong>Commit:</strong> {html.escape(str(report.get('commit', '-')))}<br>
     <strong>Started:</strong> {html.escape(str(report.get('started_at', '-')))}<br>
     <strong>Duration:</strong> {html.escape(str(report.get('duration', '-')))}<br>
     <strong>Overall status:</strong> {html.escape(report['status'])}<br>
     <strong>Pipeline:</strong> {pipeline_link}</p>
  <h2>Technical and domain checks</h2>
  <table border="1" cellspacing="0" cellpadding="6">
    <thead><tr><th>Status</th><th>Check</th><th>Details</th></tr></thead>
    <tbody>{checks}</tbody>
  </table>
  <h2>Domain SQL results</h2>
  <table border="1" cellspacing="0" cellpadding="6">
    <thead><tr>{sql_header}</tr></thead>
    <tbody>{sql_rows}</tbody>
  </table>
  <h2>Warnings</h2>
  <ul>{warning_items}</ul>
  <h2>Errors</h2>
  <ul>{error_items}</ul>
  <h2>Full report</h2>
  <p>{artifact_link}</p>
</body>
</html>
"""


def build_message(report: dict[str, Any], sender: str, recipient: str) -> EmailMessage:
    """Build a multipart plain-text and HTML email."""
    message = EmailMessage()
    message["Subject"] = f"[InfDB Weekly Validation] {report['status']} - Linear Heat Density"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(render_text(report))
    message.add_alternative(render_html(report), subtype="html")
    return message


def send_message(
    message: EmailMessage,
    host: str,
    port: int,
    username: str | None = None,
    password: str | None = None,
    starttls: bool = False,
) -> None:
    """Send a prepared message over SMTP."""
    with smtplib.SMTP(host, port, timeout=30) as smtp:
        if starttls:
            smtp.starttls(context=ssl.create_default_context())
        if username:
            if password is None:
                raise ValueError("SMTP password is required when SMTP username is set")
            smtp.login(username, password)
        smtp.send_message(message)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON validation report")
    parser.add_argument("--output-dir", type=Path, default=Path("reports"))
    parser.add_argument("--send", action="store_true", help="Send instead of preview only")
    parser.add_argument("--starttls", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = load_report(args.report)
    sender = os.environ.get("SMTP_FROM", "infdb-ci@example.invalid")
    recipient = os.environ.get("INFDB_REPORT_RECIPIENT", "need-ci@lists.lrz.de")
    message = build_message(report, sender, recipient)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "report.txt").write_text(render_text(report), encoding="utf-8")
    (args.output_dir / "report.html").write_text(render_html(report), encoding="utf-8")
    (args.output_dir / "notification.eml").write_bytes(message.as_bytes())

    if args.send:
        host = os.environ.get("SMTP_HOST")
        if not host:
            raise ValueError("SMTP_HOST is required with --send")
        send_message(
            message,
            host=host,
            port=int(os.environ.get("SMTP_PORT", "25")),
            username=os.environ.get("SMTP_USER"),
            password=os.environ.get("SMTP_PASSWORD"),
            starttls=args.starttls,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

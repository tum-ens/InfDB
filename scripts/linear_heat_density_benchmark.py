#!/usr/bin/env python3
"""Reproducible local-versus-FDW linear heat density benchmark.

The runner deliberately treats the toolchain as a black box: it executes the
same command in alternating modes, records wall time and process output, and
optionally captures database plans and a result diff.  The tool containers use
raw source schema selection. Generated ``basedata``, heat-demand and final
results remain local in each database.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import json
import os
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


def _run(command: str, env: dict[str, str], log_path: Path) -> dict:
    started = time.perf_counter()
    proc = subprocess.run(shlex.split(command), shell=False, text=True, capture_output=True, env=env)
    elapsed = time.perf_counter() - started
    log_path.write_text(proc.stdout + "\n--- STDERR ---\n" + proc.stderr)
    return {"command": command, "seconds": elapsed, "returncode": proc.returncode, "log": str(log_path)}


def _write_csv(rows: list[dict], path: Path) -> None:
    fields = ["mode", "run", "seconds", "returncode", "log"]
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: row.get(key) for key in fields} for row in rows)


def _pgpass_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:")


def _pgpass_fields(line: str) -> list[str] | None:
    fields = []
    current = []
    escaped = False
    for character in line:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(character)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields if len(fields) == 5 else None


def _pgpass_password(port: int, database: str, user: str, env: dict[str, str]) -> str | None:
    path = Path(env.get("PGPASSFILE", Path.home() / ".pgpass"))
    if not path.is_file():
        return None
    expected = ("localhost", str(port), database, user)
    for line in path.read_text().splitlines():
        if not line or line.lstrip().startswith("#"):
            continue
        fields = _pgpass_fields(line)
        if fields and all(actual == "*" or actual == value for actual, value in zip(fields[:4], expected, strict=True)):
            return fields[4]
    return None


def _validation_env(args: argparse.Namespace, base_env: dict[str, str]) -> tuple[dict[str, str], str | None]:
    explicit = (
        (args.local_db_port, args.local_db_name, args.local_db_user, args.local_db_password),
        (args.fdw_db_port, args.fdw_db_name, args.fdw_db_user, args.db_password),
    )
    if not any(password for _, _, _, password in explicit):
        return base_env, None

    existing_path = Path(base_env.get("PGPASSFILE", Path.home() / ".pgpass"))
    existing = existing_path.read_text() if existing_path.is_file() else ""
    entries = []
    for port, database, user, password in explicit:
        if password:
            entries.append(
                ":".join(_pgpass_escape(str(value)) for value in ("localhost", port, database, user, password))
            )
    fd, path = tempfile.mkstemp(prefix="infdb-benchmark-", suffix=".pgpass")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write("\n".join(entries))
            if entries and existing:
                handle.write("\n")
            handle.write(existing)
    except Exception:
        os.unlink(path)
        raise
    return {**base_env, "PGPASSFILE": path}, path


def _run_validation(
    args: argparse.Namespace,
    base_env: dict[str, str],
    local_dsn: str,
    fdw_dsn: str,
) -> subprocess.CompletedProcess[str]:
    env, temporary_pgpass = _validation_env(args, base_env)
    try:
        return subprocess.run(
            [
                sys.executable,
                str(Path(__file__).with_name("linear_heat_density_validate.py")),
                "--local-dsn",
                local_dsn,
                "--fdw-dsn",
                fdw_dsn,
                "--local-schema",
                "linear_heat_density",
                "--fdw-schema",
                "linear_heat_density",
            ],
            text=True,
            capture_output=True,
            env=env,
        )
    finally:
        if temporary_pgpass:
            os.unlink(temporary_pgpass)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ags", required=True, help="Fixed municipality code")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--output-dir", type=Path, default=Path("benchmark-results"))
    parser.add_argument("--local-db-port", type=int, default=54328, help="Local baseline port (default: 54328)")
    parser.add_argument("--local-db-name", default="infdb", help="Local baseline database (default: infdb)")
    parser.add_argument("--local-db-user", default="infdb_user", help="Local baseline username (default: infdb_user)")
    parser.add_argument("--fdw-db-port", type=int, default=54329, help="FDW destination port (default: 54329)")
    parser.add_argument("--fdw-db-name", default="infdb_dest", help="FDW destination database (default: infdb_dest)")
    parser.add_argument("--fdw-db-user", default="infdb_dest", help="FDW destination username (default: infdb_dest)")
    parser.add_argument(
        "--db-password",
        nargs="?",
        const="__prompt__",
        default=None,
        help="FDW destination password; omit the value to enter it securely at a prompt",
    )
    parser.add_argument(
        "--local-db-password",
        nargs="?",
        const="__prompt__",
        default=None,
        help="Local baseline password; omit value to prompt securely",
    )
    parser.add_argument(
        "--command",
        default=(
            "uv run python3 tools/tools.py -p linear -a {ags} "
            "--db-host localhost --db-port {db_port} --db-name {db_name} --db-user {db_user} -c"
        ),
    )
    parser.add_argument("--local-schema", default="opendata")
    parser.add_argument("--fdw-schema", default="opendata_fdw")
    parser.add_argument(
        "--fdw-input-schema",
        default=None,
        help="FDW-mode input schema override; defaults to --fdw-schema",
    )
    parser.add_argument("--local-citydb-schema", default="citydb")
    parser.add_argument("--fdw-citydb-schema", default="citydb_fdw")
    parser.add_argument(
        "--prepare-stage",
        action="store_true",
        help="Build/reuse a versioned AGS stage and use it for the staged benchmark mode",
    )
    parser.add_argument("--stage-source-snapshot", default="latest")
    parser.add_argument("--stage-pipeline-version", default="linear-v3")
    parser.add_argument("--stage-simulation-year", type=int, default=2023)
    parser.add_argument(
        "--stage-force", action="store_true", help="Rebuild staged tables even if matching cache metadata exists"
    )
    parser.add_argument("--skip-stage-validation", action="store_true")
    parser.add_argument("--stage-output", type=Path)
    parser.add_argument("--explain-sql", type=Path, help="Optional SQL file executed after each mode")
    parser.add_argument("--psql", help="Optional psql command prefix, e.g. 'psql -h localhost -p 54328 -d infdb'")
    args = parser.parse_args()
    if args.fdw_input_schema is None:
        args.fdw_input_schema = args.fdw_schema
    if args.runs < 1 or args.warmup < 0:
        parser.error("--runs must be positive and --warmup must not be negative")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    modes = [("local", args.local_schema), ("fdw", args.fdw_schema)]
    base_env = os.environ.copy()
    base_env["AGS"] = args.ags
    if args.db_password == "__prompt__":
        args.db_password = getpass.getpass("FDW destination database password: ")
    if args.local_db_password == "__prompt__":
        args.local_db_password = getpass.getpass("Local baseline database password: ")
    if args.local_db_password is None:
        args.local_db_password = _pgpass_password(args.local_db_port, args.local_db_name, args.local_db_user, base_env)
    if args.db_password is None:
        args.db_password = _pgpass_password(args.fdw_db_port, args.fdw_db_name, args.fdw_db_user, base_env)
    if (args.local_db_port, args.local_db_name) == (args.fdw_db_port, args.fdw_db_name):
        parser.error("local and FDW modes must target separate databases; configure distinct ports or database names")

    # Alternate mode order on every measured repetition to reduce cache/order bias.
    sequence = [("local", args.local_schema), ("fdw", args.fdw_schema)]

    endpoints = {
        "local": (args.local_db_port, args.local_db_name, args.local_db_user, args.local_db_password),
        "fdw": (args.fdw_db_port, args.fdw_db_name, args.fdw_db_user, args.db_password),
    }

    if args.prepare_stage:
        stage_manifest = args.stage_output or (args.output_dir / "stage.json")
        prepare_command = [
            sys.executable,
            str(Path(__file__).with_name("prepare_ags_stage.py")),
            "--ags",
            args.ags,
            "--source-snapshot",
            args.stage_source_snapshot,
            "--pipeline-version",
            args.stage_pipeline_version,
            "--simulation-year",
            str(args.stage_simulation_year),
            "--destination-host",
            "localhost",
            "--destination-port",
            str(args.fdw_db_port),
            "--destination-user",
            args.fdw_db_user,
            "--destination-database",
            args.fdw_db_name,
            "--source-host",
            "localhost",
            "--source-port",
            str(args.local_db_port),
            "--source-user",
            args.local_db_user,
            "--source-database",
            args.local_db_name,
            "--output",
            str(stage_manifest),
        ]
        if args.stage_force:
            prepare_command.append("--force")
        else:
            prepare_command.append("--reuse")
        prepare_env = {**base_env}
        if args.db_password:
            prepare_env["PGPASSWORD"] = args.db_password
        if args.local_db_password:
            prepare_env["INFDB_SOURCE_PASSWORD"] = args.local_db_password
        else:
            prepare_env.pop("INFDB_SOURCE_PASSWORD", None)
        prep = subprocess.run(prepare_command, text=True, env=prepare_env)
        if prep.returncode:
            print(
                json.dumps(
                    {
                        "phase": "stage_preparation",
                        "returncode": prep.returncode,
                    },
                    indent=2,
                )
            )
            return prep.returncode
        stage_data = json.loads(stage_manifest.read_text())
        stage_schemas = stage_data.get("schemas") or {}
        if not stage_schemas.get("opendata") or not stage_schemas.get("citydb"):
            raise RuntimeError(f"Stage manifest {stage_manifest} is missing versioned schema names")
        args.fdw_input_schema = stage_schemas["opendata"]
        args.fdw_citydb_schema = stage_schemas["citydb"]

    def run_mode(mode: str, schema: str, logfile: Path) -> dict:
        port, db_name, db_user, password = endpoints[mode]
        input_schema = args.local_schema if mode == "local" else args.fdw_input_schema
        citydb_schema = args.local_citydb_schema if mode == "local" else args.fdw_citydb_schema
        env = {
            **base_env,
            "INFDB_INPUT_SCHEMA": input_schema,
            "INFDB_INPUT_SCHEMAS": input_schema,
            "INFDB_CITYDB_SCHEMA": citydb_schema,
            "INFDB_OPENDATA_SCHEMA": input_schema,
            "INFDB_BUILDINGS_SCHEMA": "basedata",
            "INFDB_BUILDINGS_TO_STREETS_SCHEMA": "basedata",
            "INFDB_RO_HEAT_SCHEMA": "ro_heat",
            "INFDB_HEAT_DEMAND_SCHEMA": "ro_heat",
            "INFDB_LINEAR_HEAT_SCHEMA": "linear_heat_density",
            "INFDB_BENCHMARK_DB_PORT": str(port),
            "INFDB_BENCHMARK_DB_NAME": db_name,
            "INFDB_BENCHMARK_DB_USER": db_user,
        }
        if password is None:
            env.pop("INFDB_BENCHMARK_DB_PASSWORD", None)
        else:
            env["INFDB_BENCHMARK_DB_PASSWORD"] = password
        command = args.command.format(
            ags=shlex.quote(args.ags),
            mode=mode,
            schema=schema,
            db_port=port,
            db_name=shlex.quote(db_name),
            db_user=shlex.quote(db_user),
        )
        return _run(command, env, logfile)

    for warmup_index in range(args.warmup):
        for mode, schema in sequence:
            result = run_mode(mode, schema, args.output_dir / f"warmup-{warmup_index + 1}-{mode}.log")
            if result["returncode"]:
                print(json.dumps({"phase": "warmup", "mode": mode, **result}, indent=2))
                return result["returncode"]
        sequence.reverse()

    for run_index in range(1, args.runs + 1):
        for mode, schema in sequence:
            result = run_mode(mode, schema, args.output_dir / f"run-{run_index}-{mode}.log")
            rows.append({"mode": mode, "run": run_index, **result})
            if result["returncode"]:
                print(json.dumps({"phase": "measured", "mode": mode, **result}, indent=2))
                return result["returncode"]
        sequence.reverse()

    summary = {}
    for mode, _ in modes:
        samples = [row["seconds"] for row in rows if row["mode"] == mode]
        summary[mode] = {
            "runs": len(samples),
            "median_seconds": statistics.median(samples),
            "min_seconds": min(samples),
            "max_seconds": max(samples),
            "iqr_seconds": (statistics.quantiles(samples, n=4)[2] - statistics.quantiles(samples, n=4)[0])
            if len(samples) >= 4
            else None,
        }
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "ags": args.ags,
        "databases": {mode: {"port": vals[0], "name": vals[1], "user": vals[2]} for mode, vals in endpoints.items()},
        "command": args.command,
        "schemas": {
            "local": {"opendata": args.local_schema, "citydb": args.local_citydb_schema},
            "fdw": {"opendata": args.fdw_input_schema, "citydb": args.fdw_citydb_schema},
            "derived_outputs": "local in each database",
        },
        "staging": {
            "prepared": args.prepare_stage,
            "source_snapshot": args.stage_source_snapshot,
            "pipeline_version": args.stage_pipeline_version,
            "simulation_year": args.stage_simulation_year,
            "stage_manifest": str(stage_manifest) if args.prepare_stage else None,
            "stage_build_id": stage_data.get("stage_build_id") if args.prepare_stage else None,
            "source_import_run_id": stage_data.get("source_import_run_id") if args.prepare_stage else None,
        },
        "warmup": args.warmup,
        "measurements": rows,
        "summary": summary,
        "fdw_over_local_median": summary["fdw"]["median_seconds"] / summary["local"]["median_seconds"],
    }
    validation = None
    if not args.skip_stage_validation:
        pgpass_path = Path(base_env.get("PGPASSFILE", Path.home() / ".pgpass"))
        if (args.local_db_password and args.db_password) or pgpass_path.is_file():
            local_dsn = (
                f"host=localhost port={args.local_db_port} dbname={args.local_db_name} user={args.local_db_user}"
            )
            fdw_dsn = f"host=localhost port={args.fdw_db_port} dbname={args.fdw_db_name} user={args.fdw_db_user}"
            validation_proc = _run_validation(args, base_env, local_dsn, fdw_dsn)
            try:
                validation = json.loads(validation_proc.stdout)
            except json.JSONDecodeError:
                validation = {
                    "passed": False,
                    "error": validation_proc.stderr or validation_proc.stdout,
                }
            report["validation"] = validation
        else:
            report["validation"] = {
                "passed": False,
                "error": "Database passwords required for automatic validation",
            }
    (args.output_dir / "benchmark.json").write_text(json.dumps(report, indent=2) + "\n")
    _write_csv(rows, args.output_dir / "benchmark.csv")
    print(json.dumps(report, indent=2))
    if validation is not None and not validation.get("passed", False):
        return 1

    if args.explain_sql and args.psql:
        explain = subprocess.run(
            [*shlex.split(args.psql), "-f", str(args.explain_sql)],
            shell=False,
            text=True,
            capture_output=True,
            env=base_env,
        )
        (args.output_dir / "explain.txt").write_text(explain.stdout + "\n--- STDERR ---\n" + explain.stderr)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

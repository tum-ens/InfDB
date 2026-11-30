"""InfDB Tools User Interface for Multiple AGS

This module orchestrates for multiple AGS processing runs by:
- parsing CLI arguments for a profile or tool target
- loading project and tools-specific environment variables
- fetching AGS codes from the database or accepting them explicitly
- launching ``tools.sh`` subprocesses in parallel
- handling shutdown and cleanup on interruption
- logging to console and logfile tools.log

Software Prerequisites:
The package manager uv must be installed to run this script,
as it relies on the Python dependencies defined in pyproject.toml.
You can install uv with:
- Mac/Linux: curl -LsSf https://astral.sh/uv/install.sh | sh
- Windows: powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
- PyPI: pip install uv

Usage:
    Profile: uv run python3 tools/tools.py -p linear [-a AGS1,AGS2,... | -s STATE] [-n NUM_WORKERS] [-c]
    Single Tool: uv run python3 tools/tools.py -t ro-heat [-a AGS1,AGS2,... | -s STATE] [-n NUM_WORKERS] [-c]

It is intended as the Python entrypoint for bulk local processing runs across
multiple municipalities while keeping logging and interruption handling in one
place.
"""

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from pyinfdb import InfDB


def parse_state_prefix(value):
    """Validate and normalize a German federal-state AGS prefix."""
    prefix = value.strip()
    if len(prefix) != 2 or not (prefix.isascii() and prefix.isdigit()) or not 1 <= int(prefix) <= 16:
        raise argparse.ArgumentTypeError("state must be a two-digit German federal-state AGS prefix from 01 to 16")
    return prefix


def filter_ags_by_state(ags_codes, state_prefix=None):
    """Return AGS codes whose first two digits match ``state_prefix``."""
    normalized_codes = [str(ags).strip() for ags in ags_codes]
    if state_prefix is None:
        return normalized_codes
    return [ags for ags in normalized_codes if ags.startswith(state_prefix)]


def _default_host_db_endpoint(override_env: str) -> str:
    """Resolve the host-side DB endpoint, mapping Docker's host.docker.internal to localhost."""
    explicit = os.getenv(override_env)
    if explicit:
        return explicit
    env_host = os.getenv("SERVICES_POSTGRES_HOST")
    if not env_host or env_host == "host.docker.internal":
        return "localhost"
    return env_host


def parse_arguments(argv=None):
    """
    Parse and return command-line arguments for AGS processing.
    Returns:
        argparse.Namespace: An object containing the following attributes:
            - profile (str, optional): Profile name to use for processing
            - tool (str, optional): Tool name to use for processing
            - ags_list (str, optional): Comma-separated list of AGS codes
            - state_prefix (str, optional): Two-digit federal-state AGS prefix
            - clean (bool): Flag to clean schemas before running (default: False)
            - num_workers (int): Number of parallel workers to use (default: 5)
            - use_active_stage (bool): Resolve and pin a validated stage build per AGS
    """

    parser = argparse.ArgumentParser(description="Run AGS processing with specified profile or tool")
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument("-p", "--profile", type=str, help="Profile name to use")
    mode_group.add_argument("-t", "--tool", type=str, help="Tool name to use")
    selection_group = parser.add_mutually_exclusive_group()
    selection_group.add_argument(
        "-a",
        "--ags-list",
        type=str,
        default=None,
        dest="ags_list",
        help="Comma-separated AGS codes (optional, use this for manual AGS input)",
    )
    selection_group.add_argument(
        "-s",
        "--state",
        "--state-prefix",
        type=parse_state_prefix,
        default=None,
        dest="state_prefix",
        metavar="STATE",
        help="Only run AGS from this federal-state prefix (01-16, e.g. 09 for Bavaria)",
    )
    parser.add_argument("-c", "--clean", action="store_true", help="Clean schemas before running")
    parser.add_argument("-n", type=int, default=5, dest="num_workers", help="Number of parallel workers (default: 5)")
    parser.add_argument(
        "--db-host",
        default=_default_host_db_endpoint("INFDB_BENCHMARK_DB_HOST"),
        help="Database endpoint used by this host-side orchestrator (maps host.docker.internal to localhost)",
    )
    parser.add_argument(
        "--db-port",
        type=int,
        default=None,
        help="Override the host port of the InfDB PostgreSQL service",
    )
    parser.add_argument(
        "--db-name",
        default=None,
        help="Override the InfDB PostgreSQL database name",
    )
    parser.add_argument(
        "--db-user",
        default=None,
        help="Override the InfDB PostgreSQL username",
    )
    parser.add_argument(
        "--use-active-stage", action="store_true", help="Pin each AGS run to its validated active staged build"
    )
    parser.add_argument("--source-host", default=_default_host_db_endpoint("INFDB_SOURCE_HOST"))
    parser.add_argument(
        "--source-port", type=int, default=os.getenv("INFDB_SOURCE_PORT") or os.getenv("SERVICES_POSTGRES_EXPOSED_PORT")
    )
    parser.add_argument("--source-user", default=os.getenv("INFDB_SOURCE_USER") or os.getenv("SERVICES_POSTGRES_USER"))
    parser.add_argument("--source-database", default=os.getenv("INFDB_SOURCE_DB") or os.getenv("SERVICES_POSTGRES_DB"))
    parser.add_argument("--simulation-year", type=int, default=int(os.getenv("INFDB_SIMULATION_YEAR", "2023")))
    parser.add_argument("--pipeline-version", default=os.getenv("INFDB_PIPELINE_VERSION", "linear-v3"))

    args = parser.parse_args(argv)

    if args.ags_list is not None and not any(item.strip() for item in args.ags_list.split(",")):
        parser.error("--ags-list must contain at least one AGS code.")
    if not args.db_host:
        parser.error("database host required: pass --db-host or set INFDB_BENCHMARK_DB_HOST/SERVICES_POSTGRES_HOST")
    if args.use_active_stage:
        missing_source = [
            name
            for name, value in (
                ("--source-host", args.source_host),
                ("--source-port", args.source_port),
                ("--source-user", args.source_user),
                ("--source-database", args.source_database),
            )
            if value is None or value == ""
        ]
        if missing_source:
            parser.error("source connection settings required for freshness checks: " + ", ".join(missing_source))

    return args


def run_ags(command, ags, child_env=None):
    """Run the specified command for a given AGS code in a subprocess, managing lifecycle and logging output.
    Args:
        command (str): The command to run (e.g., profile or tool name)
        ags (str): The AGS code to process
     Raises:
        subprocess.CalledProcessError: If the subprocess returns a non-zero exit code, indicating failure.
    """

    if stop_event.is_set():
        return

    process = subprocess.Popen(
        ["bash", str(SCRIPT_DIR / "tools.sh"), command[0], command[1], ags],
        env=child_env or os.environ.copy(),
        start_new_session=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    with running_lock:
        running_processes.add(process)

    try:
        for line in process.stdout:
            log.info(f"[{ags}] {line.rstrip()}")
        process.wait()
        if process.returncode != 0:
            log.error(f"Process failed with return code {process.returncode} for AGS {ags}")
            raise subprocess.CalledProcessError(process.returncode, process.args)
    finally:
        with running_lock:
            running_processes.discard(process)


def read_source_import_state(args):
    """Return the newest source import, or None when revision tracking is absent."""
    psql = [
        "psql",
        "-X",
        "-h",
        args.source_host,
        "-p",
        str(args.source_port),
        "-U",
        args.source_user,
        "-d",
        args.source_database,
        "-v",
        "ON_ERROR_STOP=1",
        "-At",
        "-F",
        "|",
    ]
    env = os.environ.copy()
    source_password = os.getenv("INFDB_SOURCE_PASSWORD")
    if source_password:
        env["PGPASSWORD"] = source_password
    proc = subprocess.run(
        psql
        + [
            "-c",
            "SELECT import_run_id::text,status,started_at::text "
            "FROM infdb_metadata.import_runs "
            "ORDER BY started_at DESC,import_run_id DESC LIMIT 1",
        ],
        text=True,
        capture_output=True,
        env=env,
    )
    if proc.returncode:
        return None, proc.stderr.strip()
    fields = proc.stdout.strip().split("|", 2)
    return (fields if len(fields) == 3 else None), None


def read_baseline_registration(args, baseline_id):
    psql = [
        "psql",
        "-X",
        "-h",
        args.source_host,
        "-p",
        str(args.source_port),
        "-U",
        args.source_user,
        "-d",
        args.source_database,
        "-v",
        "ON_ERROR_STOP=1",
        "-At",
    ]
    env = os.environ.copy()
    source_password = os.getenv("INFDB_SOURCE_PASSWORD")
    if source_password:
        env["PGPASSWORD"] = source_password
    baseline_id = baseline_id.replace("'", "''")
    proc = subprocess.run(
        psql
        + [
            "-c",
            "SELECT registered_at::text FROM infdb_metadata.source_baselines "
            f"WHERE baseline_id='{baseline_id}'::uuid AND status='active'",
        ],
        text=True,
        capture_output=True,
        env=env,
    )
    if proc.returncode or not proc.stdout.strip():
        return None
    return proc.stdout.strip()


def signal_handler(sig, frame):
    """
    Handle interrupt signals (e.g., SIGINT from Ctrl+C).
    Logs the interrupt, sets the stop event to signal shutdown, and gracefully
    terminates all running child processes by sending SIGINT to their process groups.
    Args:
        sig (int): The signal number received.
        frame (FrameType): The current stack frame.
    Raises:
        KeyboardInterrupt: Always raised to propagate the interrupt.
    """

    log.info("\nInterrupt received, stopping Docker...")
    stop_event.set()
    with running_lock:
        for process in list(running_processes):
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
    raise KeyboardInterrupt


if __name__ == "__main__":
    # Determine the script directory for relative paths
    SCRIPT_DIR = Path(__file__).parent

    # Fill in local defaults without overwriting deployment-injected settings.
    load_dotenv(os.path.join(SCRIPT_DIR, "../.env"), override=False)
    load_dotenv(os.path.join(SCRIPT_DIR, "tools.env"), override=False)

    # Preserve the source DB credential before applying a destination-specific
    # password override for the host-side InfDB client and Compose children.
    source_db_password = os.getenv("INFDB_SOURCE_PASSWORD") or os.getenv("SERVICES_POSTGRES_PASSWORD")
    if source_db_password and not os.getenv("INFDB_SOURCE_PASSWORD"):
        os.environ["INFDB_SOURCE_PASSWORD"] = source_db_password

    # Parse before constructing InfDB so an optional port/db/user override is used by
    # both this process and the child Docker Compose workload. Keep INFDB_BENCHMARK_DB_HOST
    # scoped to the host-side client so a loopback value (e.g. localhost) never overrides
    # the container-side SERVICES_POSTGRES_HOST (e.g. host.docker.internal).
    args = parse_arguments()
    if args.db_port is not None:
        os.environ["INFDB_BENCHMARK_DB_PORT"] = str(args.db_port)
        os.environ["SERVICES_POSTGRES_EXPOSED_PORT"] = str(args.db_port)
    elif os.getenv("INFDB_BENCHMARK_DB_PORT"):
        os.environ["SERVICES_POSTGRES_EXPOSED_PORT"] = os.environ["INFDB_BENCHMARK_DB_PORT"]
    if args.db_name is not None:
        os.environ["INFDB_BENCHMARK_DB_NAME"] = args.db_name
        os.environ["SERVICES_POSTGRES_DB"] = args.db_name
    elif os.getenv("INFDB_BENCHMARK_DB_NAME"):
        os.environ["SERVICES_POSTGRES_DB"] = os.environ["INFDB_BENCHMARK_DB_NAME"]
    if args.db_user is not None:
        os.environ["INFDB_BENCHMARK_DB_USER"] = args.db_user
        os.environ["SERVICES_POSTGRES_USER"] = args.db_user
    elif os.getenv("INFDB_BENCHMARK_DB_USER"):
        os.environ["SERVICES_POSTGRES_USER"] = os.environ["INFDB_BENCHMARK_DB_USER"]
    benchmark_password = os.getenv("INFDB_BENCHMARK_DB_PASSWORD")
    if benchmark_password:
        os.environ["SERVICES_POSTGRES_PASSWORD"] = benchmark_password

    # Initialize InfDB handler
    infdb = InfDB(tool_name="tools", host=args.db_host)
    log = infdb.get_logger()

    # Determine the command to run based on command-line arguments
    if args.profile:
        command = ("-p", args.profile)
    elif args.tool:
        command = ("-t", args.tool)
    else:
        log.error("Either profile or tool must be specified")
        sys.exit(1)

    # Get AGS list from --ags-list option or database before cleaning schemas
    if args.ags_list:
        available_ags = [item.strip() for item in args.ags_list.split(",") if item.strip()]
    else:
        # Fetch available AGS list from infDB
        sql = """SELECT *
                    FROM opendata.scope
                    ORDER BY ags;
                """
        with infdb.connect() as db:
            ags_list = db.get_pandas(sql)
        available_ags = ags_list["ags"].tolist()

    todo_ags = filter_ags_by_state(available_ags, args.state_prefix)
    if args.state_prefix:
        log.info(f"Filtering scope to state AGS prefix: {args.state_prefix}")
    if not todo_ags:
        log.error("No AGS matched the requested selection.")
        sys.exit(1)
    log.info(f"Total AGS to process: {len(todo_ags)}")
    if len(todo_ags) < 20:
        log.info(f"AGS to process: {', '.join(todo_ags)}")

    # Check this connection without disturbing other clients. Previous code
    # terminated every PostgreSQL session in the database, which is not safe
    # when this runner shares a production database.
    log.info("Checking database connectivity...")
    with infdb.connect() as db:
        db.execute_query("SELECT 1;")

    # Drop schemas if -c flag is provided for clean development run
    if args.clean:
        with infdb.connect() as db:
            log.info("Dropping schemas for clean development run...")
            log.warning(
                "Dropping shared output schemas (including basedata) also removes schema-level FDW/tool grants; "
                "re-run services/infdb-db/030_init-roles.sh afterwards if SERVICES_POSTGRES_FDW_SCHEMAS is enabled."
            )
            db.execute_query("DROP SCHEMA IF EXISTS basedata CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS buildings_to_street CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS linear_heat_density CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS ro_heat CASCADE;")

    # Resolve the active pointer before any worker starts. Each worker receives
    # immutable schemas/build ID in its environment, so a concurrent promotion
    # cannot switch inputs halfway through a run.
    run_envs = {}
    if args.use_active_stage:
        source_state, source_state_error = read_source_import_state(args)
        if source_state_error:
            log.warning("Could not verify stage source freshness (%s); active builds remain usable", source_state_error)
        baseline_freshness = {}
        with infdb.connect() as db:
            for ags in todo_ags:
                rows = db.execute_query(
                    """SELECT b.stage_build_id::text,b.opendata_schema,b.citydb_schema,
                              b.source_revision_kind,COALESCE(b.source_import_run_id::text,''),
                              COALESCE(b.source_baseline_id::text,'')
                       FROM infdb_metadata.linear_stage_active_builds a
                       JOIN infdb_metadata.linear_stage_builds b USING (stage_build_id)
                       WHERE a.ags=%s AND a.simulation_year=%s AND a.pipeline_version=%s
                         AND b.status='validated' AND b.validated_at IS NOT NULL
                         AND EXISTS (SELECT 1 FROM infdb_metadata.linear_stage_validations v
                                     WHERE v.stage_build_id=b.stage_build_id AND v.passed)""",
                    (ags, args.simulation_year, args.pipeline_version),
                )
                if len(rows) != 1:
                    raise RuntimeError(
                        f"No unique validated active stage for AGS {ags}, year {args.simulation_year}, "
                        f"pipeline {args.pipeline_version}; refusing to start an unpinned run"
                    )
                build_id, input_schema, citydb_schema, revision_kind, import_run_id, baseline_id = rows[0]
                if revision_kind == "import_run":
                    if source_state and source_state[0] == import_run_id and source_state[1] == "succeeded":
                        log.info("Active stage for AGS %s matches latest successful source import", ags)
                    else:
                        latest = "unavailable" if not source_state else f"{source_state[0]} ({source_state[1]})"
                        log.warning(
                            "Active stage for AGS %s uses source import %s; latest source import is %s. "
                            "Keep serving the pinned validated build, then rebuild, validate, and promote.",
                            ags,
                            import_run_id,
                            latest,
                        )
                elif revision_kind == "legacy_baseline":
                    if baseline_id not in baseline_freshness:
                        baseline_freshness[baseline_id] = read_baseline_registration(args, baseline_id)
                    registered_at = baseline_freshness[baseline_id]
                    if source_state and registered_at:
                        try:
                            newer_import = datetime.fromisoformat(source_state[2]) > datetime.fromisoformat(
                                registered_at
                            )
                        except ValueError:
                            newer_import = True
                        if newer_import:
                            log.warning(
                                "Active stage for AGS %s is based on a legacy baseline and a later source import "
                                "(%s, %s) exists. Rebuild, validate, and promote when that import succeeds.",
                                ags,
                                source_state[0],
                                source_state[1],
                            )
                        else:
                            log.warning(
                                "Active stage for AGS %s uses legacy baseline %s. Its original source date is "
                                "unknown, so freshness cannot be proven until a tracked import is staged.",
                                ags,
                                baseline_id,
                            )
                    else:
                        log.warning("Cannot check freshness of legacy stage baseline %s", baseline_id)
                child_env = os.environ.copy()
                child_env.update(
                    {
                        "INFDB_STAGE_BUILD_ID": str(build_id),
                        "INFDB_INPUT_SCHEMA": input_schema,
                        "INFDB_INPUT_SCHEMAS": input_schema,
                        "INFDB_OPENDATA_SCHEMA": input_schema,
                        "INFDB_CITYDB_SCHEMA": citydb_schema,
                        "INFDB_SIMULATION_YEAR": str(args.simulation_year),
                        "INFDB_PIPELINE_VERSION": args.pipeline_version,
                    }
                )
                run_envs[ags] = child_env
                log.info("Pinned AGS %s to stage build %s (%s, %s)", ags, build_id, input_schema, citydb_schema)
    # Setup signal handler for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)
    running_processes: set[subprocess.Popen[str]] = set()
    running_lock = threading.Lock()
    stop_event = threading.Event()

    # Run AGS processing in parallel
    start_time = time.time()
    failed_ags = []
    try:
        with ThreadPoolExecutor(max_workers=args.num_workers) as executor:
            # Map futures to their AGS for better error reporting
            future_to_ags = {executor.submit(run_ags, command, ags, run_envs.get(ags)): ags for ags in todo_ags}

            for future in as_completed(future_to_ags):
                ags = future_to_ags[future]
                try:
                    future.result()
                except Exception as exc:
                    log.error(f"AGS {ags} generated an exception: {exc}")
                    failed_ags.append(ags)

    except KeyboardInterrupt:
        log.info("\nOperation cancelled by user")
        sys.exit(130)  # 128 + SIGINT, as shells report Ctrl+C

    # Log total execution time and any failed AGS
    end_time = time.time()
    log.info(f"Total execution time: {end_time - start_time:.2f} seconds")
    if failed_ags:
        log.error(f"The following AGS failed: {', '.join(failed_ags)}")

    # Report census-grid coverage gaps. These buildings may use synthetic predictions
    # or census fallback; this statistic does not identify their assignment source.
    try:
        with infdb.connect() as db:
            coverage = db.get_pandas(
                """WITH c AS (
                       SELECT DISTINCT b.gemeindeschluessel AS ags
                       FROM basedata.buildings b JOIN basedata.buildings_grid_100m g
                         ON g.geom && b.centroid AND ST_Contains(g.geom, b.centroid)
                       WHERE GREATEST(g.vor1919, g.a1919bis1948, g.a1949bis1978, g.a1979bis1990,
                                      g.a1991bis2000, g.a2001bis2010, g.a2011bis2019, g.a2020undspaeter) > 0
                   )
                   SELECT COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE gemeindeschluessel NOT IN (SELECT ags FROM c)) AS fallback
                   FROM basedata.buildings WHERE gemeindeschluessel IN ({ags_list});""",
                format_params={"ags_list": ", ".join(f"'{ags}'" for ags in todo_ags)},
            )
        total, fallback = int(coverage["total"][0]), int(coverage["fallback"][0])
        share = fallback / total if total else 0
        log.info(f"Census construction-period grid gaps: {fallback}/{total} buildings ({share:.2%})")
        if share > 0.10:
            log.warning(f"Census construction-period grid gaps exceed 10%: {share:.2%}; see assignment source counts")
    except Exception as exc:
        log.warning(f"Could not determine census construction-period grid coverage: {exc}")

    if failed_ags:
        sys.exit(1)

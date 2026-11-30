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

    args = parser.parse_args(argv)

    if args.ags_list is not None and not any(item.strip() for item in args.ags_list.split(",")):
        parser.error("--ags-list must contain at least one AGS code.")

    return args


def run_ags(command, ags):
    """Run the command for an AGS in a subprocess and stream its output.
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

    load_dotenv(os.path.join(SCRIPT_DIR, "../.env"), override=True)
    load_dotenv(os.path.join(SCRIPT_DIR, "tools.env"), override=True)

    # Initialize InfDB handler
    infdb = InfDB(tool_name="tools", host="localhost")
    log = infdb.get_logger()

    # Parse command-line arguments
    args = parse_arguments()

    # Determine the command to run based on command-line arguments
    if args.profile:
        command = ("-p", args.profile)
    elif args.tool:
        command = ("-t", args.tool)
    else:
        log.error("Either profile or tool must be specified")
        sys.exit(1)

    # Get AGS list from --ags-list option or database before terminating connections or cleaning schemas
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

    # Terminate other connections and rollback any open transactions to avoid deadlocks
    log.info("Terminating other connections to avoid deadlocks...")
    with infdb.connect() as db:
        db.execute_query("""SELECT pg_terminate_backend(pid)
                        FROM pg_stat_activity
                        WHERE pid <> pg_backend_pid();""")

        log.info("Rolling back any open transactions...")
        db.execute_query("ROLLBACK;")

    # Drop schemas if -c flag is provided for clean development run
    if args.clean:
        with infdb.connect() as db:
            log.info("Dropping schemas for clean development run...")
            db.execute_query("DROP SCHEMA IF EXISTS basedata CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS buildings_to_street CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS linear_heat_density CASCADE;")
            db.execute_query("DROP SCHEMA IF EXISTS ro_heat CASCADE;")

    # Setup signal handler for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)
    running_processes = set()
    running_lock = threading.Lock()
    stop_event = threading.Event()

    # Run AGS processing in parallel
    start_time = time.time()
    failed_ags = []
    try:
        with ThreadPoolExecutor(max_workers=args.num_workers) as executor:
            # Map futures to their AGS for better error reporting
            future_to_ags = {executor.submit(run_ags, command, ags): ags for ags in todo_ags}

            for future in as_completed(future_to_ags):
                ags = future_to_ags[future]
                try:
                    future.result()
                except Exception as exc:
                    log.error(f"AGS {ags} generated an exception: {exc}")
                    failed_ags.append(ags)

    except KeyboardInterrupt:
        log.info("\nOperation cancelled by user")
        sys.exit(0)

    # Log total execution time and any failed AGS
    end_time = time.time()
    log.info(f"Total execution time: {end_time - start_time:.2f} seconds")
    if failed_ags:
        log.warning(f"The following AGS failed: {', '.join(failed_ags)}")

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

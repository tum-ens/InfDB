#!/usr/bin/env python3
"""Install and call source-side compact remote-compute capabilities.

The current capability is read-only: it returns row counts from existing source
schema results for an AGS. It does not transfer raw geometries or execute the
full pipeline yet.
"""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("INFDB_SOURCE_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("INFDB_SOURCE_PORT", "54328")))
    parser.add_argument("--database", default=os.getenv("INFDB_SOURCE_DB", "infdb"))
    parser.add_argument("--user", default=os.getenv("INFDB_SOURCE_USER", "infdb_user"))
    parser.add_argument("--password")
    parser.add_argument("--ags")
    parser.add_argument("--install", action="store_true", help="Install the read-only remote-compute SQL function")
    args = parser.parse_args()

    password = args.password
    if password is None:
        password = getpass.getpass("Source database password: ")

    env = os.environ.copy()
    env["PGPASSWORD"] = password
    prefix = [
        "psql",
        "-h",
        args.host,
        "-p",
        str(args.port),
        "-U",
        args.user,
        "-d",
        args.database,
        "-v",
        "ON_ERROR_STOP=1",
    ]

    if args.install:
        sql_file = Path(__file__).parent / "sql" / "install_remote_compute.sql"
        proc = subprocess.run(prefix + ["-f", str(sql_file)], text=True, capture_output=True, env=env)
        print(proc.stdout, end="")
        if proc.stderr:
            print(proc.stderr, end="")
        if proc.returncode:
            return proc.returncode

    if args.ags:
        escaped = args.ags.replace("'", "''")
        proc = subprocess.run(
            prefix + ["-At", "-c", f"SELECT remote_compute.linear_profile_snapshot('{escaped}');"],
            text=True,
            capture_output=True,
            env=env,
        )
        print(proc.stdout, end="")
        if proc.stderr:
            print(proc.stderr, end="")
        return proc.returncode

    if not args.install:
        parser.print_help()
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

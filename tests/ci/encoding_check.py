"""Validate the selected Python files without requiring a system package."""

import shutil
import subprocess
import sys
from pathlib import Path


def main():
    paths = sys.argv[1:]
    if paths[:1] == ["--"]:
        paths = paths[1:]
    validator = shutil.which("isutf8")
    if validator:
        # Preserve the existing validator's interface when it is installed.
        return subprocess.run([validator, "--", *paths], check=False).returncode  # nosec B603
    failed = False
    for name in paths:
        try:
            Path(name).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())

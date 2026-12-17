#!/usr/bin/env python3
"""Phase selection for the weekend deep E2E suite (``weekend_deep_e2e.sh``)."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

ALL_PHASES: tuple[int, ...] = (1, 2, 3, 4, 5)


def parse_phases(raw: str) -> list[int]:
    """Parse a comma-separated phase list (e.g. ``'1,2,4'`` or ``'all'``) into sorted unique phase IDs."""
    cleaned = raw.strip().lower()
    if not cleaned or cleaned == "all":
        return list(ALL_PHASES)
    selected: list[int] = []
    for token in cleaned.split(","):
        item = token.strip()
        if not item:
            continue
        if not item.isdigit():
            raise ValueError(f"Invalid weekend phase {item!r}; expected integers from 1..5 or 'all'")
        num = int(item)
        if num not in ALL_PHASES:
            raise ValueError(f"Unknown weekend phase {num}; expected values from {list(ALL_PHASES)}")
        if num not in selected:
            selected.append(num)
    if not selected:
        raise ValueError("At least one weekend E2E phase must be selected")
    return sorted(selected)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parse-phases", required=True, help="Parse/validate comma-separated phases and print them")
    args = parser.parse_args(argv)

    try:
        phases = parse_phases(args.parse_phases)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(" ".join(str(p) for p in phases))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

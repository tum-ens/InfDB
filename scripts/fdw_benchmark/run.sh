#!/usr/bin/env bash
# Full measurement as documented in docs/mkdocs/docs/development/fdw-performance.md.
# Network profiles: name:rtt_ms:rate_mbit:runs:warmup
set -euo pipefail
cd "$(dirname "$0")"
OUT=${1:-results.jsonl}
python3 bench.py none:0:0:5:1 --check --plans --out "$OUT"
python3 bench.py lan1g:3:1000:3:1 lan100:3:100:3:1 --out "$OUT"
# Whole Oberhausen (464 MB) takes over 3 minutes per attempt at 20 Mbit/s; it scales like Neuburg.
python3 bench.py wan:20:20:3:1 --skip oberhausen_all --out "$OUT"
python3 summarize.py "$OUT"

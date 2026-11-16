# FDW benchmark

Compares reading InfDB building data from a local table with reading it through `postgres_fdw`
from a second database, under emulated network conditions. Results and interpretation:
[docs: FDW performance](../../docs/mkdocs/docs/development/fdw-performance.md).

## Requirements

- Docker, about 4 CPUs and 7 GB RAM free.
- A running InfDB database container with `opendata.building_view`, `opendata.grid_cells`
  and `opendata.bkg_vg5000_gem` (e.g. the demo setup). The data is only read.

## Run

```bash
cd scripts/fdw_benchmark
SOURCE_CONTAINER=infdb-demo-postgres-1 ./setup.sh   # two PostGIS containers, data copy, FDW servers
./run.sh results.jsonl                              # about 1 to 1.5 hours
python3 summarize.py results.jsonl                  # Markdown tables
docker rm -f fdwb-src fdwb-tgt && docker network rm fdwbench
```

`bench.py --help` lists the options. A network profile is `name:rtt_ms:rate_mbit:runs:warmup`;
the queries and the municipality codes (Neuburg, Oberhausen) are defined at the top of `bench.py`.

## Files

| File | Content |
| --- | --- |
| `setup.sh` | Source and target containers, data copy, `tc` helper image |
| `servers.sql` | FDW server variants `def`, `fetch`, `gis`, `gisfetch` on the target |
| `bench.py` | Measurement; one JSON line per attempt, plus row checks and `EXPLAIN ANALYZE` plans |
| `summarize.py` | Tables: medians, effect of `fetch_size`, import time and break-even |
| `run.sh` | The full measurement as documented |
| `results-2026-11-16.jsonl` | Raw data of the documented run |

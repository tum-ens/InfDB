"""Benchmark: local table vs. postgres_fdw variants under emulated network conditions.

Run setup.sh first. Then, for example:

    python3 bench.py none:0:0:5:1 --check --plans
    python3 bench.py lan1g:3:1000:3:1 lan100:3:100:3:1
    python3 bench.py wan:20:20:3:1 --skip oberhausen_all

A scenario is name:rtt_ms:rate_mbit:runs:warmup (rate 0 = unlimited). The emulated round-trip
time is split evenly over both containers' egress; the bandwidth limit applies to the source's
egress, which carries the query results. Every attempt (warm-up and measured) is written to the
output file as one JSON line; summarize.py turns the file into tables.

What is measured: psql \\timing inside the target container, i.e. planning, execution, the transfer
from the source (FDW variants) and the transfer of the result to psql over the local socket
(output discarded). The last part is the same for local and FDW variants. Received bytes are the
target's eth0 counters per attempt (all network traffic of the target, including protocol overhead).
"""

import argparse
import json
import os
import platform
import random
import re
import subprocess
import time

SRC, TGT = "fdwb-src", "fdwb-tgt"
TC_IMAGE = "fdwb-tc:local"
TIMEOUT_MS = 240_000
NEUBURG, OBERHAUSEN = "09185149", "05119000"
BOX_2KM = "ST_MakeEnvelope(661347, 5400501, 663347, 5402501, 25832)"
SELECT_VARIANTS = ["local", "def", "fetch", "gis", "gisfetch"]
IMPORT_VARIANTS = ["local", "def", "fetch", "gisfetch"]


def table(variant: str, name: str) -> str:
    return f"opendata.{name}" if variant == "local" else f"f_{variant}.{name}"


def municipality(code):
    return lambda v: (
        "SELECT id, gemeindeschluessel, height, building_function_code, geometry "
        f"FROM {table(v, 'building_view')} WHERE gemeindeschluessel = '{code}'"
    )


SELECT_CASES = {
    # Whole municipality: the filter on gemeindeschluessel is pushed down in every FDW variant.
    "neuburg_all": municipality(NEUBURG),
    "oberhausen_all": municipality(OBERHAUSEN),
    # Spatial filter only: pushed down only with extensions 'postgis'.
    "box_2km": lambda v: (
        f"SELECT id, geometry FROM {table(v, 'building_view')} WHERE ST_Intersects(geometry, {BOX_2KM})"
    ),
    # Local grid joined with remote buildings: the join always runs locally.
    "raster_join": lambda v: (
        f"SELECT g.id, count(*) FROM opendata.grid_cells g JOIN {table(v, 'building_view')} b "
        "ON ST_Intersects(g.geom, ST_PointOnSurface(b.geometry)) "
        f"WHERE b.gemeindeschluessel = '{NEUBURG}' AND g.resolution_meters = 100 GROUP BY g.id"
    ),
    # Join of two foreign tables of the same server: can run entirely on the source.
    "boundary_join": lambda v: (
        f"SELECT b.id FROM {table(v, 'building_view')} b JOIN {table(v, 'bkg_vg5000_gem')} g "
        f"ON ST_Intersects(b.geometry, g.geom) WHERE g.ags = '{NEUBURG}'"
    ),
}

# Local copy of one municipality: copy, spatial index, statistics.
IMPORT_CASES = {
    "import_neuburg": lambda v: (
        f"CREATE TABLE bench_import AS SELECT * FROM {table(v, 'building_view')} "
        f"WHERE gemeindeschluessel = '{NEUBURG}'; "
        "CREATE INDEX ON bench_import USING gist (geometry); ANALYZE bench_import;"
    ),
}


# Upper bound for one docker/psql call: the statement timeout plus room for connecting and tc.
PROCESS_TIMEOUT_S = TIMEOUT_MS / 1000 + 60


def sh(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=PROCESS_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        # A hanging docker call is reported like a failed statement; the run goes on.
        return subprocess.CompletedProcess(args, 124, "", f"process timeout after {PROCESS_TIMEOUT_S:.0f} s")


def psql(sql, *extra):
    return sh(
        [
            "docker",
            "exec",
            "-e",
            f"PGOPTIONS=-c statement_timeout={TIMEOUT_MS}",
            TGT,
            "psql",
            "-U",
            "postgres",
            "-d",
            "bench",
            "-X",
            *extra,
            "-c",
            sql,
        ]
    )


def timed(sql):
    r = sh(
        [
            "docker",
            "exec",
            "-e",
            f"PGOPTIONS=-c statement_timeout={TIMEOUT_MS}",
            TGT,
            "psql",
            "-U",
            "postgres",
            "-d",
            "bench",
            "-X",
            "-q",
            "-o",
            "/dev/null",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            "\\timing on",
            "-c",
            sql,
        ]
    )
    times = re.findall(r"Time: ([\d.]+) ms", r.stdout)
    if r.returncode or not times:
        return None, (r.stderr or r.stdout).strip()[:300]
    return float(times[-1]), None


def net_bytes():
    out = sh(["docker", "exec", TGT, "cat", "/proc/net/dev"]).stdout
    for line in out.splitlines():
        if line.strip().startswith("eth0:"):
            fields = line.split(":", 1)[1].split()
            return int(fields[0]), int(fields[8])
    raise RuntimeError("eth0 not found in target container")


def tc(container, *args):
    return sh(["docker", "run", "--rm", "--net", f"container:{container}", "--cap-add", "NET_ADMIN", TC_IMAGE, *args])


def netem(container, delay_ms, rate_mbit):
    tc(container, "qdisc", "del", "dev", "eth0", "root")
    if delay_ms == 0 and rate_mbit == 0:
        return
    args = ["qdisc", "replace", "dev", "eth0", "root", "netem", "delay", f"{delay_ms}ms", "limit", "100000"]
    if rate_mbit:
        args += ["rate", f"{rate_mbit}mbit"]
    r = tc(container, *args)
    if r.returncode:
        raise RuntimeError(r.stderr)


def reset_network():
    """Remove shaping from both containers, each on its own so one failure does not skip the other."""
    for container in (SRC, TGT):
        tc(container, "qdisc", "del", "dev", "eth0", "root")


def set_network(rtt_ms, rate_mbit):
    netem(SRC, rtt_ms / 2, rate_mbit)
    netem(TGT, rtt_ms / 2, 0)


def qdisc_stats(container):
    return tc(container, "-s", "qdisc", "show", "dev", "eth0").stdout.strip()


def cases(skip):
    for name, build in SELECT_CASES.items():
        for v in SELECT_VARIANTS:
            if name not in skip:
                yield name, v, "select", build(v)
    for name, build in IMPORT_CASES.items():
        for v in IMPORT_VARIANTS:
            if name not in skip:
                yield name, v, "import", build(v)


def run_case(kind, sql):
    if kind == "import":
        psql("DROP TABLE IF EXISTS bench_import;", "-q")
    rx0, tx0 = net_bytes()
    ms, err = timed(sql)
    rx1, tx1 = net_bytes()
    return ms, err, rx1 - rx0, tx1 - tx0


def check(out, skip):
    """Same rows in every variant: row count and an order-independent hash per case.

    Raises if a check query fails or a variant returns other rows than the local table.
    """
    results, problems = {}, []
    for name, v, kind, sql in cases(skip):
        if kind != "select":
            continue
        r = psql(f"SELECT count(*), md5(string_agg(md5(s::text), '' ORDER BY md5(s::text))) FROM ({sql}) s", "-At")
        results[(name, v)] = r.stdout.strip()
        if r.returncode or not r.stdout.strip():
            problems.append(f"{name}/{v}: {r.stderr.strip()[:120]}")
        out.write(
            json.dumps(
                {
                    "type": "check",
                    "case": name,
                    "variant": v,
                    "result": r.stdout.strip(),
                    "error": r.stderr.strip()[:300] or None,
                }
            )
            + "\n"
        )
    for (name, v), result in results.items():
        if v != "local" and result != results.get((name, "local")):
            problems.append(f"{name}/{v}: {result} differs from local {results.get((name, 'local'))}")
    if problems:
        raise SystemExit("Row check failed:\n" + "\n".join(problems))


def plans(out, scenario, skip):
    for name, v, kind, sql in cases(skip):
        if kind != "select":
            continue
        r = psql(f"EXPLAIN (ANALYZE, VERBOSE, BUFFERS, FORMAT JSON) {sql}", "-At")
        plan = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
        out.write(
            json.dumps(
                {
                    "type": "plan",
                    "scenario": scenario,
                    "case": name,
                    "variant": v,
                    "plan": plan,
                    "error": r.stderr.strip()[:300] or None,
                }
            )
            + "\n"
        )


def environment():
    info = json.loads(sh(["docker", "info", "--format", "{{json .}}"]).stdout or "{}")
    image = sh(["docker", "inspect", TGT, "--format", "{{.Config.Image}}"]).stdout.strip()
    return {
        "machine": platform.machine(),
        "system": platform.system(),
        "docker_ncpu": info.get("NCPU"),
        "docker_mem_bytes": info.get("MemTotal"),
        "image": image,
        "server_version": psql("SHOW server_version", "-At").stdout.strip(),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="+", help="name:rtt_ms:rate_mbit:runs:warmup")
    ap.add_argument("--out", default="results.jsonl")
    ap.add_argument("--seed", type=int, default=20261116)
    ap.add_argument("--skip", nargs="*", default=[], help="case names to leave out")
    ap.add_argument("--check", action="store_true", help="compare result rows across variants (no shaping)")
    ap.add_argument("--plans", action="store_true", help="store EXPLAIN ANALYZE plans per case and variant")
    a = ap.parse_args()
    skip = set(a.skip)

    with open(a.out, "a") as out:
        out.write(
            json.dumps(
                {
                    "type": "env",
                    "date": time.strftime("%Y-%m-%d"),
                    "seed": a.seed,
                    "argv": {**vars(a), "out": os.path.basename(a.out)},
                    **environment(),
                }
            )
            + "\n"
        )
        for spec in a.scenarios:
            name, rtt, rate, runs, warm = spec.split(":")
            rtt, rate, runs, warm = float(rtt), int(rate), int(runs), int(warm)
            try:
                set_network(rtt, rate)
                if a.check:
                    check(out, skip)
                if a.plans:
                    plans(out, name, skip)
                timed_out = set()
                all_cases = list(cases(skip))
                for rep in range(warm + runs):
                    order = all_cases[:]
                    random.Random(f"{a.seed}-{name}-{rep}").shuffle(order)
                    for case, v, kind, sql in order:
                        if (case, v) in timed_out:
                            continue
                        ms, err, rx, tx = run_case(kind, sql)
                        if err and ("statement timeout" in err or "process timeout" in err):
                            timed_out.add((case, v))
                        rec = {
                            "type": "run",
                            "scenario": name,
                            "rtt_ms": rtt,
                            "rate_mbit": rate,
                            "rep": rep,
                            "warmup": rep < warm,
                            "case": case,
                            "variant": v,
                            "kind": kind,
                            "ms": ms,
                            "rx_bytes": rx,
                            "tx_bytes": tx,
                            "error": err,
                        }
                        out.write(json.dumps(rec) + "\n")
                        out.flush()
                        shown = "-" if ms is None else round(ms)
                        print(
                            f"{name:<7} rep{rep} {case:<15} {v:<8} {shown:>8} ms rx={rx / 1e6:7.1f} MB {err or ''}",
                            flush=True,
                        )
                out.write(
                    json.dumps({"type": "qdisc", "scenario": name, "src": qdisc_stats(SRC), "tgt": qdisc_stats(TGT)})
                    + "\n"
                )
            finally:
                reset_network()
                psql("DROP TABLE IF EXISTS bench_import;", "-q")


if __name__ == "__main__":
    main()

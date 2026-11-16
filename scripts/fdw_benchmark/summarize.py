"""Turn the JSON lines written by bench.py into Markdown tables.

Usage: python3 summarize.py results.jsonl
Only measured attempts count (warm-up attempts and failed attempts are left out).
"""

import collections
import json
import statistics
import sys

PREFERRED_ORDER = ["none", "lan1g", "lan100", "wan"]
VARIANTS = ["local", "def", "fetch", "gis", "gisfetch"]


def load(path):
    runs = collections.defaultdict(list)
    errors = collections.Counter()
    env, checks = [], collections.defaultdict(dict)
    for line in open(path):
        r = json.loads(line)
        if r["type"] == "env":
            env.append(r)
        if r["type"] == "check":
            checks[r["case"]][r["variant"]] = r["result"] if not r["error"] else f"error: {r['error'][:60]}"
        if r["type"] != "run":
            continue
        if r["error"]:  # counted with warm-up attempts: a timeout there skips the measured ones
            errors[(r["scenario"], r["case"], r["variant"], r["error"].splitlines()[0][:60])] += 1
            continue
        if r["warmup"]:
            continue
        runs[(r["scenario"], r["case"], r["variant"])].append(r)
    return runs, errors, env, checks


def med(rows, key="ms"):
    return statistics.median(r[key] for r in rows)


def fmt_ms(ms):
    if ms is None:
        return "–"
    return f"{ms / 1000:.1f} s" if ms >= 10_000 else f"{ms:.0f} ms"


def main(path):
    runs, errors, env, checks = load(path)
    seen = list(dict.fromkeys([k[0] for k in runs] + [k[0] for k in errors]))
    scenarios = sorted(seen, key=lambda s: PREFERRED_ORDER.index(s) if s in PREFERRED_ORDER else len(PREFERRED_ORDER))
    cases = list(dict.fromkeys(k[1] for k in runs))

    e = env[0] if env else {}
    print(
        f"Environment: {e.get('machine')} {e.get('system')}, Docker {e.get('docker_ncpu')} CPUs, "
        f"image {e.get('image')}, PostgreSQL {e.get('server_version')}\n"
    )

    if checks:
        print("## Result rows: count and hash compared with the local table\n")
        for case, by_variant in checks.items():
            ref = by_variant.get("local")
            bad = [v for v, res in by_variant.items() if res != ref]
            rows = ref.split("|")[0] if ref else "?"
            print(f"- {case}: {rows} rows, " + ("identical in all variants" if not bad else f"DIFFERENT: {bad}"))
        print()

    print("## Median time per attempt (min to max), received MB\n")
    for case in cases:
        variants = [v for v in VARIANTS if any((s, case, v) in runs for s in scenarios)]
        print(f"### {case}\n")
        print("| network | " + " | ".join(variants) + " | MB (FDW) |")
        print("|---" * (len(variants) + 2) + "|")
        for s in scenarios:
            cells, mb = [], ""
            for v in variants:
                rows = runs.get((s, case, v))
                if not rows:
                    cells.append("timeout" if any(k[:3] == (s, case, v) for k in errors) else "–")
                    continue
                lo, hi = min(r["ms"] for r in rows), max(r["ms"] for r in rows)
                cells.append(f"{fmt_ms(med(rows))} ({fmt_ms(lo)} to {fmt_ms(hi)}, n={len(rows)})")
                if v == "gisfetch":
                    mb = f"{med(rows, 'rx_bytes') / 1e6:.1f}"
            print(f"| {s} | " + " | ".join(cells) + f" | {mb} |")
        print()

    print("## fetch_size 10000: time with / time without (same other options)\n")
    print("| network | case | fetch / def | gisfetch / gis |")
    print("|---|---|---|---|")
    for s in scenarios:
        for case in cases:
            ratios = []
            for base, with_fetch in (("def", "fetch"), ("gis", "gisfetch")):
                a, b = runs.get((s, case, base)), runs.get((s, case, with_fetch))
                ratios.append(f"{med(b) / med(a):.2f}" if a and b else "–")
            print(f"| {s} | {case} | " + " | ".join(ratios) + " |")
    print()

    print("## Local copy of Neuburg: import time and break-even\n")
    print("Break-even = import / (FDW read − local read): number of whole-municipality reads after which")
    print("the local copy has paid off.\n")
    print("| network | variant | import | FDW read | local read | break-even reads |")
    print("|---|---|---|---|---|---|")
    for s in scenarios:
        local = runs.get((s, "neuburg_all", "local"))
        for v in ("def", "fetch", "gisfetch"):
            imp, fdw = runs.get((s, "import_neuburg", v)), runs.get((s, "neuburg_all", v))
            if not (imp and fdw and local):
                continue
            gain = med(fdw) - med(local)
            be = f"{med(imp) / gain:.1f}" if gain > 0 else "–"
            print(f"| {s} | {v} | {fmt_ms(med(imp))} | {fmt_ms(med(fdw))} | {fmt_ms(med(local))} | {be} |")
    print()

    if errors:
        print("## Failed attempts\n")
        for (s, case, v, msg), n in sorted(errors.items()):
            print(f"- {s} {case} {v}: {n}× {msg}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "results.jsonl")

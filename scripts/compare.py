#!/usr/bin/env python3
"""Summarize guidellm runs: per-rate TTFT / TPOT / throughput table + summary.md.

Usage:
    python3 scripts/compare.py <run-dir>          # summarize every *.json in the dir
    python3 scripts/compare.py <file.json> [...]  # summarize specific result files

Writes summary.md next to the input file(s). When a directory holds two or more
result files (e.g. plain + llmd), a combined TTFT comparison table is added —
that is the demo punchline (router-aware scheduling vs blind round-robin).
Stdlib only.
"""
import glob
import json
import os
import sys


def num(value):
    """request_totals entries may be numbers or {count: n} dicts."""
    if isinstance(value, dict):
        return value.get("count")
    return value


def load_rows(path):
    with open(path) as f:
        data = json.load(f)
    rows = []
    for b in data.get("benchmarks") or []:
        m = b.get("metrics") or {}
        strategy = (b.get("config") or {}).get("strategy") or {}

        def stat(family, scope="successful", key="mean"):
            fam = m.get(family) or {}
            sc = fam.get(scope) or {}
            return sc.get(key)

        def pct(family, name):
            fam = m.get(family) or {}
            sc = fam.get("successful") or {}
            return (sc.get("percentiles") or {}).get(name)

        totals = m.get("request_totals") or {}
        rows.append({
            "rate": strategy.get("rate"),
            "rps": stat("requests_per_second"),
            "out_tps": stat("output_tokens_per_second"),
            "ttft_mean": stat("time_to_first_token_ms"),
            "ttft_p50": pct("time_to_first_token_ms", "p50"),
            "ttft_p95": pct("time_to_first_token_ms", "p95"),
            "tpot_mean": stat("time_per_output_token_ms"),
            "ok": num(totals.get("successful")) if isinstance(totals, dict) else None,
            "incomplete": num(totals.get("incomplete")) if isinstance(totals, dict) else None,
        })
    rows.sort(key=lambda r: (r["rate"] is None, r["rate"] if r["rate"] is not None else 0))
    return rows


def fmt(value, dec=1):
    if value is None:
        return "-"
    return f"{value:.{dec}f}"


def detail_table(label, rows):
    lines = [f"### {label}", "",
             "| rate (req/s) | req/s | out tok/s | TTFT mean (ms) | TTFT p50 (ms) | TTFT p95 (ms) | TPOT mean (ms) | ok / incomplete |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {fmt(r['rate'])} | {fmt(r['rps'], 2)} | {fmt(r['out_tps'], 1)} "
            f"| {fmt(r['ttft_mean'])} | {fmt(r['ttft_p50'])} | {fmt(r['ttft_p95'])} "
            f"| {fmt(r['tpot_mean'])} | {r['ok'] if r['ok'] is not None else '-'} / {r['incomplete'] if r['incomplete'] is not None else '-'} |")
    return lines + [""]


def compare_table(results):
    """Per-rate TTFT p50/p95 across every result file."""
    lines = ["### TTFT comparison (p50 / p95, ms)", "",
             "| rate (req/s) | " + " | ".join(results.keys()) + " |",
             "|---|" + "---|" * len(results)]
    rates = sorted({r["rate"] for rows in results.values() for r in rows if r["rate"] is not None})
    for rate in rates:
        cells = []
        for rows in results.values():
            match = next((r for r in rows if r["rate"] == rate), None)
            cells.append(f"{fmt(match['ttft_p50'])} / {fmt(match['ttft_p95'])}" if match else "-")
        lines.append(f"| {fmt(rate)} | " + " | ".join(cells) + " |")
    return lines + [""]


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    paths = []
    for arg in argv[1:]:
        if os.path.isdir(arg):
            found = sorted(glob.glob(os.path.join(arg, "*.json")))
            if not found:
                sys.exit(f"no *.json result files in {arg}")
            paths.extend(found)
        else:
            paths.append(arg)

    results = {}
    for path in paths:
        results[os.path.basename(path)] = load_rows(path)

    report = ["# Benchmark summary", ""]
    for name, rows in results.items():
        report.extend(detail_table(name, rows))
    if len(results) >= 2:
        report.extend(compare_table(results))

    out_path = os.path.join(os.path.dirname(os.path.abspath(paths[0])), "summary.md")
    with open(out_path, "w") as f:
        f.write("\n".join(report))

    print("\n".join(report))
    print(f"written: {out_path}")


if __name__ == "__main__":
    main(sys.argv)

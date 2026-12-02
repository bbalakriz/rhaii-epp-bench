#!/usr/bin/env python3
"""Summarize guidellm runs: per-rate tables + a 4-panel comparison figure.

Usage:
    python3 scripts/compare.py <run-dir>          # every *.json in the dir
    python3 scripts/compare.py <file.json> [...]  # specific result files

Writes summary.md and comparison.png next to the input file(s). When a
directory holds two or more result files (e.g. plain + llmd), a combined TTFT
table and the comparison figure are added — the demo punchline (router-aware
scheduling vs blind round-robin).

Panels (numbers derived from the result JSONs, nothing hardcoded):
  1. TTFT mean + p50          3. effective prefix-cache hit rate (TTFT < 500ms)
  2. TTFT tail (p95 / p99)    4. inter-token latency p50 + p95

Tables are stdlib-only; the figure needs matplotlib (bundled in the
quay.io/balki404/guidellm image).
"""
import glob
import json
import os
import sys

HIT_TTFT_MS = 500  # "cache hit" = first token served this fast (warm prefix)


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

        reqs = (b.get("requests") or {}).get("successful") or []
        ttfts = [r["time_to_first_token_ms"] for r in reqs
                 if r.get("time_to_first_token_ms") is not None]
        prompt_tokens = next((r.get("prompt_tokens") for r in reqs
                              if r.get("prompt_tokens")), None)
        hits = sum(1 for t in ttfts if t < HIT_TTFT_MS)

        totals = m.get("request_totals") or {}
        rows.append({
            "rate": strategy.get("rate"),
            "rps": stat("requests_per_second"),
            "out_tps": stat("output_tokens_per_second"),
            "ttft_mean": stat("time_to_first_token_ms"),
            "ttft_p50": pct("time_to_first_token_ms", "p50"),
            "ttft_p95": pct("time_to_first_token_ms", "p95"),
            "ttft_p99": pct("time_to_first_token_ms", "p99"),
            "tpot_mean": stat("time_per_output_token_ms"),
            "itl_p50": pct("inter_token_latency_ms", "p50"),
            "itl_p95": pct("inter_token_latency_ms", "p95"),
            "e2e_p95": pct("request_latency", "p95"),
            "hit_rate": 100.0 * hits / len(ttfts) if ttfts else None,
            "n": len(reqs),
            "prompt_tokens": prompt_tokens,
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
             "| rate (req/s) | req/s | out tok/s | TTFT mean (ms) | TTFT p50 (ms) | TTFT p95 (ms) | TPOT mean (ms) | hit% (<500ms) | ok / incomplete |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {fmt(r['rate'])} | {fmt(r['rps'], 2)} | {fmt(r['out_tps'], 1)} "
            f"| {fmt(r['ttft_mean'])} | {fmt(r['ttft_p50'])} | {fmt(r['ttft_p95'])} "
            f"| {fmt(r['tpot_mean'])} | {fmt(r['hit_rate'], 0)} "
            f"| {r['ok'] if r['ok'] is not None else '-'} / {r['incomplete'] if r['incomplete'] is not None else '-'} |")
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


def display_name(filename):
    low = os.path.basename(filename).lower()
    if "llmd" in low or "epp" in low or "router" in low:
        return "llm-d EPP"
    if "plain" in low or "rr" in low or "vllm" in low:
        return "Plain Round-Robin"
    return os.path.basename(filename).rsplit(".", 1)[0]


def order_pair(names):
    """(baseline, comparison): plain/round-robin first, llm-d/EPP second."""
    llmd = next((n for n in names
                 if "llmd" in n.lower() or "epp" in n.lower() or "router" in n.lower()), None)
    if llmd and len(names) == 2:
        return next(n for n in names if n != llmd), llmd
    ordered = sorted(names)
    return ordered[0], ordered[-1]


# --- figure -------------------------------------------------------------------

NAVY, RED, GRAY, ORANGE = "#1f3b73", "#d62728", "#8da0cb", "#e8871e"
GREEN, TEAL = "#2e8b57", "#008080"


def _pick(rows, rate, key):
    return next((r for r in rows if r["rate"] == rate), None)


def make_figure(results, out_png):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if len(results) < 2:
        return None
    plain_key, llmd_key = order_pair(list(results.keys()))
    a_name, b_name = display_name(plain_key), display_name(llmd_key)
    a_rows, b_rows = results[plain_key], results[llmd_key]
    rates = sorted({r["rate"] for r in a_rows + b_rows if r["rate"] is not None})

    first_row = _pick(a_rows, rates[0], "prompt_tokens")
    prompt_tokens = (first_row or {}).get("prompt_tokens") or 0
    fig, axes = plt.subplots(2, 2, figsize=(16, 10))
    fig.suptitle("Benchmark Results: Plain Round-Robin vs llm-d EPP "
                 f"({fmt(prompt_tokens, 0)}-token prompts, "
                 "shared prefixes, 3x GPU EKS, internal gateway)",
                 fontsize=13, fontweight="bold")

    def style(ax, title, ylabel):
        ax.set_title(title, fontsize=11)
        ax.set_xlabel("Constant Arrival Rate (req/s)")
        ax.set_ylabel(ylabel)
        ax.set_xticks(rates)
        ax.grid(True, alpha=0.3)

    def line(ax, rows, key, color, ls, marker, label):
        vals = []
        for r in rates:
            row = _pick(rows, r, key)
            vals.append(row[key] if row and row[key] is not None else None)
        ax.plot(rates, vals, color=color, ls=ls, marker=marker, label=label)

    # 1. TTFT mean + p50
    ax = axes[0][0]
    line(ax, a_rows, "ttft_mean", NAVY, "--", "o", f"{a_name} (mean)")
    line(ax, b_rows, "ttft_mean", RED, "-", "s", f"{b_name} (mean)")
    line(ax, a_rows, "ttft_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "ttft_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "1. Mean & Median TTFT", "TTFT (ms)")
    for r in rates:
        pa, pb = _pick(a_rows, r, "ttft_mean"), _pick(b_rows, r, "ttft_mean")
        if pa and pb and pa["ttft_mean"]:
            reduction = 100 * (pa["ttft_mean"] - pb["ttft_mean"]) / pa["ttft_mean"]
            text = f"-{reduction:.0f}%" if reduction >= 0 else f"+{-reduction:.0f}%"
            ax.annotate(text, (r, pb["ttft_mean"]), textcoords="offset points",
                        xytext=(0, 10), ha="center", fontsize=8, color=GREEN,
                        bbox=dict(boxstyle="round,pad=0.2", fc="#eafaf0", ec=GREEN, lw=0.5))
    ax.legend(fontsize=8)

    # 2. TTFT tail
    ax = axes[0][1]
    line(ax, a_rows, "ttft_p99", GRAY, ":", "o", f"{a_name} (p99)")
    line(ax, a_rows, "ttft_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "ttft_p99", ORANGE, "-.", "s", f"{b_name} (p99)")
    line(ax, b_rows, "ttft_p95", RED, "-", "s", f"{b_name} (p95)")
    style(ax, "2. Tail Latency: p95 & p99 TTFT Under Load", "Tail TTFT (ms)")
    pa, pb = _pick(a_rows, rates[-1], "ttft_p95"), _pick(b_rows, rates[-1], "ttft_p95")
    qa, qb = _pick(a_rows, rates[-1], "ttft_p99"), _pick(b_rows, rates[-1], "ttft_p99")
    if pa and pb and qa and qb:
        ax.annotate(f"At {fmt(rates[-1])} req/s: p95 {fmt(pb['ttft_p95'], 0)} vs {fmt(pa['ttft_p95'], 0)}ms; "
                    f"p99 {fmt(qb['ttft_p99'], 0)} vs {fmt(qa['ttft_p99'], 0)}ms",
                    (0.02, 0.92), xycoords="axes fraction", fontsize=8, color=GREEN,
                    bbox=dict(boxstyle="round,pad=0.3", fc="#eafaf0", ec=GREEN, lw=0.5))
    ax.legend(fontsize=8)

    # 3. cache hit rate
    ax = axes[1][0]
    width = 0.38
    a_hits = [(_pick(a_rows, r, "hit_rate") or {}).get("hit_rate") or 0 for r in rates]
    b_hits = [(_pick(b_rows, r, "hit_rate") or {}).get("hit_rate") or 0 for r in rates]
    ax.bar([r - width / 2 for r in rates], a_hits, width, color=NAVY, label=f"{a_name}")
    ax.bar([r + width / 2 for r in rates], b_hits, width, color=RED, label=f"{b_name}")
    for r, ha, hb in zip(rates, a_hits, b_hits):
        ax.text(r - width / 2, ha + 1.5, f"{ha:.0f}%", ha="center", fontsize=8, color=NAVY)
        ax.text(r + width / 2, hb + 1.5, f"{hb:.0f}%", ha="center", fontsize=8, color=RED)
    ax.set_xticks(rates)
    ax.set_xticklabels([fmt(r) for r in rates])
    ax.set_ylim(0, 112)
    style(ax, f"3. Effective Prefix-Cache Hit Rate (TTFT < {HIT_TTFT_MS}ms)", "Cache Hit Rate (%)")
    ax.legend(fontsize=8, loc="upper left")

    # 4. ITL
    ax = axes[1][1]
    line(ax, a_rows, "itl_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "itl_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "itl_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "itl_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "4. Streaming Decode Latency (ITL)", "Inter-Token Latency (ms/token)")
    pa, pb = _pick(a_rows, rates[-1], "itl_p95"), _pick(b_rows, rates[-1], "itl_p95")
    ea, eb = _pick(a_rows, rates[-1], "e2e_p95"), _pick(b_rows, rates[-1], "e2e_p95")
    if pa and pb and ea and eb:
        red_itl = 100 * (pa["itl_p95"] - pb["itl_p95"]) / pa["itl_p95"]
        red_e2e = 100 * (ea["e2e_p95"] - eb["e2e_p95"]) / ea["e2e_p95"]
        sgn = lambda v: f"-{v:.0f}%" if v >= 0 else f"+{-v:.0f}%"
        ax.annotate(f"At {fmt(rates[-1])} req/s: p95 ITL {sgn(red_itl)} "
                    f"({fmt(pb['itl_p95'])} vs {fmt(pa['itl_p95'])}ms); "
                    f"p95 E2E {sgn(red_e2e)} ({fmt(eb['e2e_p95'])} vs {fmt(ea['e2e_p95'])}s)",
                    (0.02, 0.70), xycoords="axes fraction", fontsize=8, color=TEAL,
                    bbox=dict(boxstyle="round,pad=0.3", fc="#e8f6f6", ec=TEAL, lw=0.5))
    ax.legend(fontsize=8, loc="upper left")

    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(out_png, dpi=150)
    return out_png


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

    out_dir = os.path.dirname(os.path.abspath(paths[0]))
    report = ["# Benchmark summary", ""]
    for name, rows in results.items():
        report.extend(detail_table(name, rows))
    if len(results) >= 2:
        report.extend(compare_table(results))

    try:
        png = make_figure(results, os.path.join(out_dir, "comparison.png"))
        if png:
            report.insert(1, f"![comparison](comparison.png)")
            report.insert(2, "")
            print(f"written: {png}")
    except ImportError:
        print("note: matplotlib not available — tables only "
              "(run inside quay.io/balki404/guidellm for the figure)")

    out_path = os.path.join(out_dir, "summary.md")
    with open(out_path, "w") as f:
        f.write("\n".join(report))

    print("\n".join(report))
    print(f"written: {out_path}")


if __name__ == "__main__":
    main(sys.argv)

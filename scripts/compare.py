#!/usr/bin/env python3
"""Summarize guidellm runs: per-level tables + a 4-panel comparison figure.

Usage:
    python3 scripts/compare.py <run-dir>          # every *.json in the dir
    python3 scripts/compare.py <file.json> [...]  # specific result files

Writes summary.md and comparison.png next to the input file(s). When a
directory holds two or more result files (e.g. plain + llmd), a combined TTFT
table and the comparison figure are added.

Load model: closed-loop concurrent users (guidellm 'concurrent' profile) —
the x-axis is users, each sending the next request as soon as their previous
one finishes. Panels (all numbers derived from the result JSONs):
  1. TTFT p50 / p95 vs users
  2. TPOT p50 / p95 vs users (per-request time_per_output_token_ms)
  3. SLO compliance bars — % of requests meeting TTFT <= 1s AND TPOT <= 50ms
  4. End-to-end request latency p50 / p95 + max-users-@-SLO callout
Max users @ SLO = highest user level with >= 95% compliant requests.

Tables are stdlib-only; the figure needs matplotlib (bundled in the
quay.io/balki404/guidellm image).
"""
import glob
import json
import os
import sys

# Interactive-service SLO (DistServe/vLLM `--goodput` convention):
# first token within 1s, steady stream fast enough to read.
# TPOT bar is 75ms (~13 tok/s): the qwen38-27B/L40S decode floor is ~60ms mean
# even idle, so a 50ms bar would be unreachable at ANY load on this hardware.
SLO_TTFT_MS = 1000
SLO_TPOT_MS = 75
SLO_PASS_PCT = 95  # level counts as "sustained" at >= this compliance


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
        # concurrent profile -> strategy.streams (users); rate profiles -> rate
        load = strategy.get("streams")
        is_rate = load is None
        if is_rate:
            load = strategy.get("rate")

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
        tpots = [r["time_per_output_token_ms"] for r in reqs
                 if r.get("time_per_output_token_ms") is not None]
        compliant = sum(1 for t, p in zip(ttfts, tpots)
                        if t <= SLO_TTFT_MS and p <= SLO_TPOT_MS)
        n = min(len(ttfts), len(tpots))
        prompt_tokens = next((r.get("prompt_tokens") for r in reqs
                              if r.get("prompt_tokens")), None)

        totals = m.get("request_totals") or {}
        rows.append({
            "load": load,
            "is_rate": is_rate,
            "rps": stat("requests_per_second"),
            "out_tps": stat("output_tokens_per_second"),
            "ttft_mean": stat("time_to_first_token_ms"),
            "ttft_p50": pct("time_to_first_token_ms", "p50"),
            "ttft_p95": pct("time_to_first_token_ms", "p95"),
            "tpot_mean": stat("time_per_output_token_ms"),
            "tpot_p50": pct("time_per_output_token_ms", "p50"),
            "tpot_p95": pct("time_per_output_token_ms", "p95"),
            "e2e_p50": pct("request_latency", "p50"),
            "e2e_p95": pct("request_latency", "p95"),
            "slo_pct": 100.0 * compliant / n if n else None,
            "n": n,
            "prompt_tokens": prompt_tokens,
            "ok": num(totals.get("successful")) if isinstance(totals, dict) else None,
            "incomplete": num(totals.get("incomplete")) if isinstance(totals, dict) else None,
        })
    rows.sort(key=lambda r: (r["load"] is None, r["load"] if r["load"] is not None else 0))
    return rows


def fmt(value, dec=1):
    if value is None:
        return "-"
    return f"{value:.{dec}f}"


def max_users_at_slo(rows):
    """Highest user level with >= SLO_PASS_PCT compliant requests."""
    ok = [r["load"] for r in rows
          if r["load"] is not None and r["slo_pct"] is not None
          and r["slo_pct"] >= SLO_PASS_PCT]
    return max(ok) if ok else 0


def load_unit(rows):
    """'rps' for constant-rate profiles, 'users' for closed-loop."""
    return "rps" if any(r.get("is_rate") for r in rows) else "users"


def detail_table(label, rows):
    unit = load_unit(rows)
    lines = [f"### {label}", "",
             f"| {unit} | req/s | out tok/s | TTFT p50/p95 (ms) | TPOT p50/p95 (ms) | E2E p95 (s) | SLO ok % (TTFT<={SLO_TTFT_MS}ms, TPOT<={SLO_TPOT_MS}ms) | ok / incomplete |",
             "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(
            f"| {fmt(r['load'], 1 if unit == 'rps' else 0)} | {fmt(r['rps'], 2)} | {fmt(r['out_tps'], 1)} "
            f"| {fmt(r['ttft_p50'], 0)} / {fmt(r['ttft_p95'], 0)} "
            f"| {fmt(r['tpot_p50'], 1)} / {fmt(r['tpot_p95'], 1)} "
            f"| {fmt(r['e2e_p95'])} "
            f"| {fmt(r['slo_pct'], 0)} "
            f"| {r['ok'] if r['ok'] is not None else '-'} / {r['incomplete'] if r['incomplete'] is not None else '-'} |")
    return lines + [""]


def compare_table(results):
    unit = load_unit(next(iter(results.values())))
    level_word = "rate level" if unit == "rps" else "user level"
    lines = [f"### TTFT p50 / p95 (ms) by {level_word}", "",
             f"| {unit} | " + " | ".join(results.keys()) + " |",
             "|---|" + "---|" * len(results)]
    levels = sorted({r["load"] for rows in results.values() for r in rows if r["load"] is not None})
    for level in levels:
        cells = []
        for rows in results.values():
            match = next((r for r in rows if r["load"] == level), None)
            cells.append(f"{fmt(match['ttft_p50'], 0)} / {fmt(match['ttft_p95'], 0)}" if match else "-")
        unit = load_unit(next(iter(results.values())))
        lines.append(f"| {fmt(level, 1 if unit == 'rps' else 0)} | " + " | ".join(cells) + " |")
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


def _pick(rows, load, key):
    return next((r for r in rows if r["load"] == load), None)


def make_figure(results, out_png):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if len(results) < 2:
        return None
    plain_key, llmd_key = order_pair(list(results.keys()))
    a_name, b_name = display_name(plain_key), display_name(llmd_key)
    a_rows, b_rows = results[plain_key], results[llmd_key]
    levels = sorted({r["load"] for r in a_rows + b_rows if r["load"] is not None})

    first_row = _pick(a_rows, levels[0], "prompt_tokens")
    prompt_tokens = (first_row or {}).get("prompt_tokens") or 0
    a_max = max_users_at_slo(a_rows)
    b_max = max_users_at_slo(b_rows)
    unit = load_unit(a_rows)
    unit_label = "Target rps" if unit == "rps" else "Concurrent Users"
    max_word = "max rps @ SLO" if unit == "rps" else "max users @ SLO"

    fig, axes = plt.subplots(2, 2, figsize=(16, 10))
    fig.suptitle("Benchmark Results: Plain Round-Robin vs llm-d EPP "
                 f"({fmt(prompt_tokens, 0)}-token prompts, 3x GPU EKS, internal gateway)\n"
                 f"SLO: TTFT<={SLO_TTFT_MS / 1000:g}s, TPOT<={SLO_TPOT_MS}ms — "
                 f"{max_word}: {a_name} {a_max} vs {b_name} {b_max}",
                 fontsize=13, fontweight="bold")

    def style(ax, title, ylabel):
        ax.set_title(title, fontsize=11)
        ax.set_xlabel(unit_label)
        ax.set_ylabel(ylabel)
        ax.set_xticks(levels)
        ax.grid(True, alpha=0.3)

    def line(ax, rows, key, color, ls, marker, label):
        vals = []
        for lv in levels:
            row = _pick(rows, lv, key)
            vals.append(row[key] if row and row[key] is not None else None)
        ax.plot(levels, vals, color=color, ls=ls, marker=marker, label=label)

    # 1. TTFT p50/p95
    ax = axes[0][0]
    line(ax, a_rows, "ttft_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "ttft_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "ttft_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "ttft_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "1. Time to First Token", "TTFT (ms)")
    for lv in levels:
        pa, pb = _pick(a_rows, lv, "ttft_p95"), _pick(b_rows, lv, "ttft_p95")
        if pa and pb and pa["ttft_p95"]:
            reduction = 100 * (pa["ttft_p95"] - pb["ttft_p95"]) / pa["ttft_p95"]
            text = f"-{reduction:.0f}%" if reduction >= 0 else f"+{-reduction:.0f}%"
            ax.annotate(text, (lv, pb["ttft_p95"]), textcoords="offset points",
                        xytext=(0, 10), ha="center", fontsize=8, color=GREEN,
                        bbox=dict(boxstyle="round,pad=0.2", fc="#eafaf0", ec=GREEN, lw=0.5))
    ax.legend(fontsize=8)

    # 2. TPOT p50/p95
    ax = axes[0][1]
    line(ax, a_rows, "tpot_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "tpot_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "tpot_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "tpot_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "2. Decode Speed (Time per Output Token)", "TPOT (ms/token)")
    ax.legend(fontsize=8)

    # 3. SLO compliance
    ax = axes[1][0]
    width = 0.38
    a_slo = [(_pick(a_rows, lv, "slo_pct") or {}).get("slo_pct") or 0 for lv in levels]
    b_slo = [(_pick(b_rows, lv, "slo_pct") or {}).get("slo_pct") or 0 for lv in levels]
    ax.bar([lv - width / 2 for lv in levels], a_slo, width, color=NAVY, label=f"{a_name}")
    ax.bar([lv + width / 2 for lv in levels], b_slo, width, color=RED, label=f"{b_name}")
    for lv, ha, hb in zip(levels, a_slo, b_slo):
        ax.text(lv - width / 2, ha + 1.5, f"{ha:.0f}%", ha="center", fontsize=8, color=NAVY)
        ax.text(lv + width / 2, hb + 1.5, f"{hb:.0f}%", ha="center", fontsize=8, color=RED)
    ax.axhline(SLO_PASS_PCT, color=GRAY, lw=1, ls="--", alpha=0.7)
    ax.text(levels[0], SLO_PASS_PCT + 2, f"sustained (>= {SLO_PASS_PCT}%)", fontsize=8, color=GRAY)
    ax.set_xticks(levels)
    ax.set_ylim(0, 112)
    style(ax, f"3. SLO Compliance (TTFT<={SLO_TTFT_MS}ms, TPOT<={SLO_TPOT_MS}ms)", "Compliant Requests (%)")
    ax.legend(fontsize=8, loc="upper right")

    # 4. E2E latency + headline callout
    ax = axes[1][1]
    line(ax, a_rows, "e2e_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "e2e_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "e2e_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "e2e_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "4. End-to-End Request Latency", "E2E Latency (s)")
    ax.annotate(f"Max users @ SLO: {a_name} {a_max} vs {b_name} {b_max}",
                (0.02, 0.92), xycoords="axes fraction", fontsize=9, color=TEAL,
                bbox=dict(boxstyle="round,pad=0.3", fc="#e8f6f6", ec=TEAL, lw=0.5))
    ax.legend(fontsize=8, loc="lower right")

    fig.tight_layout(rect=(0, 0, 1, 0.94))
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
        rows_label = display_name(name) if len(results) >= 2 else name
        report.extend(detail_table(f"{rows_label} ({name})", rows))
    if len(results) >= 2:
        report.extend(compare_table(results))
        any_unit = load_unit(next(iter(results.values())))
        max_word = "Max rps @ SLO" if any_unit == "rps" else "Max concurrent users @ SLO"
        report.extend([
            "## Headline",
            "",
            f"{max_word} (TTFT<={SLO_TTFT_MS}ms, TPOT<={SLO_TPOT_MS}ms, "
            f">= {SLO_PASS_PCT}% of requests):",
            "",
        ] + [f"- {display_name(k)}: **{max_users_at_slo(v)}**" for k, v in results.items()]
            + [""])

    try:
        png = make_figure(results, os.path.join(out_dir, "comparison.png"))
        if png:
            report.insert(1, "![comparison](comparison.png)")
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

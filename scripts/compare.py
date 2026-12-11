#!/usr/bin/env python3
"""Summarize guidellm runs (round robin vs llm-d EPP): tables, metrics and charts.

Usage:
    python3 scripts/compare.py <run-dir>                    # every *.json in the dir
    python3 scripts/compare.py <file.json> [...]            # specific result files
    python3 scripts/compare.py <run-dir> --charts           # + metrics.json and charts/*.png
    python3 scripts/compare.py <run-dir> --charts --pptx    # + charts/charts.pptx (native, editable charts)
    python3 scripts/compare.py <run-dir> --charts-only      # charts/metrics only; leave summary.md and
                                                            #   comparison.png untouched

Default outputs (next to the input files): summary.md and comparison.png (4-panel figure).
--charts adds, in <run-dir>/charts/:
    metrics.json          every per-step number used by the charts and the client deck
    full_results.md       every metric at every step, round robin · EPP side by side
    p95_ttft.png          p95 TTFT by step with the 1 s strict and 3 s client thresholds
    ttft_median_p95.png   median and p95 TTFT by step
    slo_attainment.png    share of requests meeting TTFT <= 1 s and TPOT <= 75 ms, with the 95% line
    side_by_side.png      six paired bar charts (median/p95 TTFT, <=3 s share, TPOT p95, E2E p95, req/s)
    holistic.png          3x4 grid: TTFT / TPOT / E2E at p50, p90, p95, p99
    load_profile.png      offered arrival rate over time (the stepped sweep)
    input_lengths.png     measured prompt length distribution (baseline run)
--pptx writes the same charts as native PowerPoint charts (needs python-pptx).

Load model: the runs in this repo use guidellm's "constant" profile, i.e. a stepped, open loop sweep:
each step holds a fixed arrival rate (req/s) for max_duration seconds, regardless of how fast earlier
requests complete. Closed loop "concurrent" runs (strategy.streams) are also handled; the x axis then
shows users instead of req/s.

Metric definitions (identical everywhere these numbers are used):
  * Latency statistics (mean, p50/p90/p95/p99, max) and throughput are guidellm's own per-step
    statistics over successful requests (warm up excluded by guidellm).
  * Per-request shares (TTFT > 1 s, TTFT > 3 s, TTFT <= 3 s, strict SLO met) are computed over the
    same request population guidellm uses for those statistics: successful requests whose
    info.timings.first_request_iteration >= benchmark.start_time.
  * Strict SLO: TTFT <= 1000 ms AND TPOT <= 75 ms per request; a step passes at >= 95% of requests.

Tables are stdlib only; PNGs need matplotlib (bundled in quay.io/balki404/guidellm); --pptx needs
python-pptx (pip install python-pptx).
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
CLIENT_TTFT_MS = 3000  # client threshold: share of requests with TTFT above / within 3 s

# Prompt length histogram bins (tokens), 512 wide, last bin open ended.
INPUT_BIN_LABELS = ['<512', '512–1K', '1–1.5K', '1.5–2K', '2–2.5K', '2.5–3K', '3–3.5K', '3.5–4K', '4K+']

# Chart specs shared by the PNG and PPTX renderers (and by the client deck builder).
# side by side: (title, metric key, scale, number format, plain language caption)
SIDE_BY_SIDE = [
    ('Median TTFT (s)', 'ttft_p50', 0.001, '0.0', 'Typical wait for the first word. Lower = snappier.'),
    ('p95 TTFT (s)', 'ttft_p95', 0.001, '0.0', 'Wait for the slowest 1 in 20 users. Lower = fewer complaints.'),
    ('Requests with TTFT ≤3 s', 'lt3s', 0.01, '0%', 'Share meeting HSBC’s 3 s target. Higher is better.'),
    ('p95 time per output token (ms)', 'tpot_p95', 1, '0', 'Gap between words while streaming. Lower = smoother.'),
    ('p95 end to end latency (s)', 'e2e_p95', 1, '0', 'Time until the whole answer is done. Lower is better.'),
    ('Delivered throughput (req/s)', 'rps', 1, '0.0', 'Requests completed per second. Higher = more work per GPU.'),
]
# holistic grid rows: (name, unit, metric key prefix, scale, number format); columns: (percentile, meaning)
HOLISTIC_ROWS = [('Time to first token', 'seconds', 'ttft', 0.001, '0.0'),
                 ('Time per output token', 'milliseconds', 'tpot', 1, '0'),
                 ('End to end latency', 'seconds', 'e2e', 1, '0')]
HOLISTIC_COLS = [('p50', 'typical request'), ('p90', 'slowest 1 in 10'), ('p95', 'slowest 1 in 20'),
                 ('p99', 'slowest 1 in 100')]
# full results table: (label, key, format, better direction: 1 higher is better, -1 lower is better)
FULL_TABLE = [('Delivered throughput (req/s)', 'rps', '{:.2f}', 1), ('Output tokens/s', 'otps', '{:,.0f}', 1),
              ('TTFT mean (ms)', 'ttft_mean', '{:,.0f}', -1), ('TTFT p50 (ms)', 'ttft_p50', '{:,.0f}', -1),
              ('TTFT p95 (ms)', 'ttft_p95', '{:,.0f}', -1), ('TTFT p99 (ms)', 'ttft_p99', '{:,.0f}', -1),
              ('TTFT max (ms)', 'ttft_max', '{:,.0f}', -1), ('TPOT p95 (ms)', 'tpot_p95', '{:,.0f}', -1),
              ('End to end p95 (s)', 'e2e_p95', '{:.1f}', -1), ('Requests with TTFT ≤3 s', 'lt3s', '{:.1f}%', 1),
              ('Strict SLO met (TTFT ≤1 s & TPOT ≤75 ms)', 'slo_ok', '{:.0f}%', 1)]


def num(value):
    """request_totals entries may be numbers or {count: n} dicts."""
    if isinstance(value, dict):
        return value.get("count")
    return value


# --- metrics --------------------------------------------------------------------------------------

def _stats_population(b, reqs):
    """Successful requests in guidellm's statistics population (warm up excluded)."""
    start = b.get("start_time")
    if start is None:
        return reqs
    sel = [r for r in reqs
           if ((r.get("info") or {}).get("timings") or {}).get("first_request_iteration") is not None
           and r["info"]["timings"]["first_request_iteration"] >= start]
    return sel or reqs


def load_run(path):
    """Parse one guidellm result JSON into per-step rows plus run level facts."""
    with open(path) as f:
        data = json.load(f)
    spec = (data.get("config") or {}).get("spec") or {}
    step_seconds = next((c.get("seconds") for c in spec.get("constraints") or []
                         if c.get("kind") == "max_duration"), None)
    rows, prompt_tokens = [], []
    for b in data.get("benchmarks") or []:
        m = b.get("metrics") or {}
        strategy = (b.get("config") or {}).get("strategy") or {}
        # concurrent profile -> strategy.streams (users); rate profiles -> rate
        load = strategy.get("streams")
        is_rate = load is None
        if is_rate:
            load = strategy.get("rate")

        def stat(family, key="mean"):
            return ((m.get(family) or {}).get("successful") or {}).get(key)

        def pct(family, name):
            return (((m.get(family) or {}).get("successful") or {}).get("percentiles") or {}).get(name)

        reqs = (b.get("requests") or {}).get("successful") or []
        prompt_tokens.extend(r["prompt_tokens"] for r in reqs if r.get("prompt_tokens"))
        pop = _stats_population(b, reqs)
        ttfts = [r["time_to_first_token_ms"] for r in pop if r.get("time_to_first_token_ms") is not None]
        pairs = [(r["time_to_first_token_ms"], r["time_per_output_token_ms"]) for r in pop
                 if r.get("time_to_first_token_ms") is not None and r.get("time_per_output_token_ms") is not None]
        n_t, n_p = len(ttfts), len(pairs)
        totals = m.get("request_totals") or {}
        tot = {k: num(totals.get(k)) for k in ("successful", "errored", "incomplete", "total")}
        slo_ok = 100.0 * sum(1 for t, p in pairs if t <= SLO_TTFT_MS and p <= SLO_TPOT_MS) / n_p if n_p else None
        rows.append({
            "load": load, "rate": load, "is_rate": is_rate,
            "rps": stat("requests_per_second"), "otps": stat("output_tokens_per_second"),
            "out_tps": stat("output_tokens_per_second"), "conc": stat("request_concurrency"),
            "ttft_mean": stat("time_to_first_token_ms"), "ttft_max": stat("time_to_first_token_ms", "max"),
            "ttft_p50": pct("time_to_first_token_ms", "p50"), "ttft_p90": pct("time_to_first_token_ms", "p90"),
            "ttft_p95": pct("time_to_first_token_ms", "p95"), "ttft_p99": pct("time_to_first_token_ms", "p99"),
            "tpot_mean": stat("time_per_output_token_ms"),
            "tpot_p50": pct("time_per_output_token_ms", "p50"), "tpot_p90": pct("time_per_output_token_ms", "p90"),
            "tpot_p95": pct("time_per_output_token_ms", "p95"), "tpot_p99": pct("time_per_output_token_ms", "p99"),
            "itl_p95": pct("inter_token_latency_ms", "p95"),
            "e2e_p50": pct("request_latency", "p50"), "e2e_p90": pct("request_latency", "p90"),
            "e2e_p95": pct("request_latency", "p95"), "e2e_p99": pct("request_latency", "p99"),
            "gt1s": 100.0 * sum(t > SLO_TTFT_MS for t in ttfts) / n_t if n_t else None,
            "gt3s": 100.0 * sum(t > CLIENT_TTFT_MS for t in ttfts) / n_t if n_t else None,
            "lt3s": 100.0 * sum(t <= CLIENT_TTFT_MS for t in ttfts) / n_t if n_t else None,
            "slo_ok": slo_ok, "slo_pct": slo_ok, "n": n_p,
            "prompt_tokens": next((r.get("prompt_tokens") for r in reqs if r.get("prompt_tokens")), None),
            "tot": tot, "ok": tot["successful"], "incomplete": tot["incomplete"],
        })
    rows.sort(key=lambda r: (r["load"] is None, r["load"] if r["load"] is not None else 0))
    return {"rows": rows, "rates": [r["load"] for r in rows], "step_seconds": step_seconds,
            "profile": spec.get("profile"), "data": (spec.get("data") or [None])[0],
            "prompt_tokens": prompt_tokens}


def load_rows(path):
    return load_run(path)["rows"]


def input_histogram(prompt_tokens):
    """Share of requests per 512-token prompt bin (INPUT_BIN_LABELS)."""
    counts = [0] * len(INPUT_BIN_LABELS)
    for t in prompt_tokens:
        counts[min(t // 512, len(INPUT_BIN_LABELS) - 1)] += 1
    total = sum(counts) or 1
    return counts, [c / total for c in counts]


def row_at(rows, load):
    return next((r for r in rows if r["load"] is not None and abs(r["load"] - load) < 1e-9), None)


def max_users_at_slo(rows):
    """Highest load level with >= SLO_PASS_PCT compliant requests."""
    ok = [r["load"] for r in rows
          if r["load"] is not None and r["slo_pct"] is not None and r["slo_pct"] >= SLO_PASS_PCT]
    return max(ok) if ok else 0


# --- tables ----------------------------------------------------------------------------------------

def fmt(value, dec=1):
    if value is None:
        return "-"
    return f"{value:.{dec}f}"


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
        lines.append(f"| {fmt(level, 1 if unit == 'rps' else 0)} | " + " | ".join(cells) + " |")
    return lines + [""]


def full_results_table(a_rows, b_rows):
    """Markdown: every metric at every step, baseline · EPP (same content as the deck table)."""
    levels = [r["load"] for r in a_rows]
    lines = ["| Metric (round robin · EPP) | " + " | ".join(f"{lv:g} req/s" for lv in levels) + " |",
             "|---|" + "---|" * len(levels)]
    for name, key, f, _ in FULL_TABLE:
        cells = []
        for lv in levels:
            a, b = row_at(a_rows, lv), row_at(b_rows, lv)
            cells.append(f"{f.format(a[key])} · {f.format(b[key])}" if a and b else "-")
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    cells = []
    for lv in levels:
        ta, tb = row_at(a_rows, lv)["tot"], row_at(b_rows, lv)["tot"]
        cells.append(f"{ta['successful']}/{ta['errored']}/{ta['incomplete']} · "
                     f"{tb['successful']}/{tb['errored']}/{tb['incomplete']}")
    lines.append("| Requests ok / errored / incomplete | " + " | ".join(cells) + " |")
    return lines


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


# --- 4-panel figure (summary.md) -------------------------------------------------------------------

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

    ax = axes[0][1]
    line(ax, a_rows, "tpot_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "tpot_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "tpot_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "tpot_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "2. Decode Speed (Time per Output Token)", "TPOT (ms/token)")
    ax.legend(fontsize=8)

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

    ax = axes[1][1]
    line(ax, a_rows, "e2e_p95", NAVY, "--", "o", f"{a_name} (p95)")
    line(ax, b_rows, "e2e_p95", RED, "-", "s", f"{b_name} (p95)")
    line(ax, a_rows, "e2e_p50", GRAY, ":", "^", f"{a_name} (p50)")
    line(ax, b_rows, "e2e_p50", ORANGE, "-.", "D", f"{b_name} (p50)")
    style(ax, "4. End-to-End Request Latency", "E2E Latency (s)")
    ax.annotate(f"Max {unit} @ SLO: {a_name} {a_max} vs {b_name} {b_max}",
                (0.02, 0.92), xycoords="axes fraction", fontsize=9, color=TEAL,
                bbox=dict(boxstyle="round,pad=0.3", fc="#e8f6f6", ec=TEAL, lw=0.5))
    ax.legend(fontsize=8, loc="lower right")

    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(out_png, dpi=150)
    plt.close(fig)
    return out_png


# --- deck style charts: PNG (matplotlib) ---------------------------------------------------------

C_RR, C_EPP, C_INK, C_GRID = "#6B7A90", "#EE0000", "#14181F", "#E3E7EC"
C_AMBER, C_GREEN, C_RR_LIGHT, C_EPP_LIGHT = "#B7791F", "#1A7F4B", "#AAB3BF", "#FF9A9A"


def _mpl():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.family": ["Red Hat Display", "Red Hat Text", "Arial", "DejaVu Sans"],
                         "axes.edgecolor": "#D5DAE1", "axes.labelcolor": "#5E6773",
                         "xtick.color": "#5E6773", "ytick.color": "#5E6773", "axes.titleweight": "bold",
                         "axes.titlecolor": C_INK, "axes.spines.top": False, "axes.spines.right": False})
    return plt


def _ax_style(ax, title=None, ylabel=None, xlabel="Offered req/s per step"):
    if title:
        ax.set_title(title, fontsize=11)
    if ylabel:
        ax.set_ylabel(ylabel, fontsize=9)
    if xlabel:
        ax.set_xlabel(xlabel, fontsize=9)
    ax.grid(axis="y", color=C_GRID, lw=0.75)
    ax.set_axisbelow(True)
    ax.set_ylim(bottom=0)


def _series(rows, levels, key, scale=1.0):
    out = []
    for lv in levels:
        r = row_at(rows, lv)
        out.append(r[key] * scale if r and r[key] is not None else float("nan"))
    return out


def _lines(ax, levels, a_vals, b_vals, labels=True, fmt_str="{:.1f}"):
    x = list(range(len(levels)))
    ax.plot(x, a_vals, color=C_RR, marker="o", lw=2.25, label="Round robin")
    ax.plot(x, b_vals, color=C_EPP, marker="o", lw=2.25, label="llm-d EPP")
    ax.set_xticks(x, [f"{lv:g}" for lv in levels])
    if labels:
        for i, (a, b) in enumerate(zip(a_vals, b_vals)):
            ax.annotate(fmt_str.format(a), (i, a), textcoords="offset points", xytext=(0, 7), ha="center",
                        fontsize=8, color=C_RR, fontweight="bold")
            ax.annotate(fmt_str.format(b), (i, b), textcoords="offset points", xytext=(0, -13), ha="center",
                        fontsize=8, color=C_EPP, fontweight="bold")


def make_chart_pngs(run_a, run_b, out_dir):
    """Render every deck chart type for one baseline/EPP pair. Returns the list of files written."""
    plt = _mpl()
    a_rows, b_rows = run_a["rows"], run_b["rows"]
    levels = [r["load"] for r in a_rows]
    written = []

    def save(fig, name):
        path = os.path.join(out_dir, name)
        fig.tight_layout()
        fig.savefig(path, dpi=160)
        plt.close(fig)
        written.append(path)

    # p95 TTFT with thresholds
    fig, ax = plt.subplots(figsize=(9, 5))
    _lines(ax, levels, _series(a_rows, levels, "ttft_p95", 0.001), _series(b_rows, levels, "ttft_p95", 0.001))
    ax.axhline(SLO_TTFT_MS / 1000, color=C_GREEN, ls="--", lw=1.5, label="1 s strict SLO")
    ax.axhline(CLIENT_TTFT_MS / 1000, color=C_AMBER, ls="--", lw=1.5, label="3 s client threshold")
    _ax_style(ax, "p95 time to first token (s) by offered arrival rate", "p95 TTFT (s)")
    ax.legend(frameon=False, fontsize=9, ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.14))
    save(fig, "p95_ttft.png")

    # median and p95 TTFT
    fig, ax = plt.subplots(figsize=(9, 5))
    x = list(range(len(levels)))
    for key, rows, col, lab, mk in [("ttft_p95", a_rows, C_RR, "Round robin p95", "o"),
                                    ("ttft_p95", b_rows, C_EPP, "llm-d EPP p95", "o"),
                                    ("ttft_p50", a_rows, C_RR_LIGHT, "Round robin median", "o"),
                                    ("ttft_p50", b_rows, C_EPP_LIGHT, "llm-d EPP median", "o")]:
        ax.plot(x, _series(rows, levels, key, 0.001), color=col, marker=mk, lw=2.25, label=lab)
    ax.set_xticks(x, [f"{lv:g}" for lv in levels])
    _ax_style(ax, "Time to first token (s): median and p95 by step", "TTFT (s)")
    ax.legend(frameon=False, fontsize=9, ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.14))
    save(fig, "ttft_median_p95.png")

    # strict SLO attainment
    fig, ax = plt.subplots(figsize=(9, 5))
    _lines(ax, levels, _series(a_rows, levels, "slo_ok", 0.01), _series(b_rows, levels, "slo_ok", 0.01),
           labels=False)
    for i, b in enumerate(_series(b_rows, levels, "slo_ok", 0.01)):
        ax.annotate(f"{b:.0%}", (i, b), textcoords="offset points", xytext=(0, 7), ha="center", fontsize=8,
                    color=C_EPP, fontweight="bold")
    ax.axhline(SLO_PASS_PCT / 100, color=C_GREEN, ls="--", lw=1.5, label=f"{SLO_PASS_PCT}% target")
    _ax_style(ax, f"SLO attainment (TTFT ≤{SLO_TTFT_MS / 1000:g} s and TPOT ≤{SLO_TPOT_MS} ms)", "% of requests")
    ax.set_ylim(0, 1.1)
    ax.yaxis.set_major_formatter(plt.matplotlib.ticker.PercentFormatter(1.0))
    ax.legend(frameon=False, fontsize=9, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.14))
    save(fig, "slo_attainment.png")

    # side by side bars
    fig, axes = plt.subplots(2, 3, figsize=(15, 8))
    x = list(range(len(levels)))
    w = 0.38
    for ax, (title, key, scale, f, cap) in zip(axes.flat, SIDE_BY_SIDE):
        a, b = _series(a_rows, levels, key, scale), _series(b_rows, levels, key, scale)
        ax.bar([i - w / 2 for i in x], a, w, color=C_RR, label="Round robin")
        ax.bar([i + w / 2 for i in x], b, w, color=C_EPP, label="llm-d EPP")
        ax.set_xticks(x, [f"{lv:g}" for lv in levels])
        _ax_style(ax, title, None, None)
        if f == "0%":
            ax.yaxis.set_major_formatter(plt.matplotlib.ticker.PercentFormatter(1.0))
            ax.set_ylim(0, 1.15)
        if len(levels) <= 5:
            for i, (va, vb) in enumerate(zip(a, b)):
                lab = (lambda v: f"{v:.0%}") if f == "0%" else (lambda v: f"{v:.1f}" if f == "0.0" else f"{v:.0f}")
                ax.text(i - w / 2, va, lab(va), ha="center", va="bottom", fontsize=7, fontweight="bold")
                ax.text(i + w / 2, vb, lab(vb), ha="center", va="bottom", fontsize=7, fontweight="bold")
        ax.set_xlabel(cap, fontsize=8.5, style="italic", color="#5E6773")
    axes.flat[0].legend(frameon=False, fontsize=9, loc="upper left")
    fig.suptitle("Round robin vs llm-d EPP · x axis: offered arrival rate per step (req/s)", fontsize=12,
                 fontweight="bold", color=C_INK)
    save(fig, "side_by_side.png")

    # holistic 3x4 grid
    fig, axes = plt.subplots(3, 4, figsize=(16, 9.5), sharex=True)
    for i, (name, unit, key, scale, f) in enumerate(HOLISTIC_ROWS):
        for j, (pc, sub) in enumerate(HOLISTIC_COLS):
            ax = axes[i][j]
            ax.plot(x, _series(a_rows, levels, f"{key}_{pc}", scale), color=C_RR, marker="o", ms=4, lw=1.75,
                    label="Round robin")
            ax.plot(x, _series(b_rows, levels, f"{key}_{pc}", scale), color=C_EPP, marker="o", ms=4, lw=1.75,
                    label="llm-d EPP")
            ax.set_xticks(x, [f"{lv:g}" for lv in levels], fontsize=8)
            _ax_style(ax, f"{pc} · {sub}" if i == 0 else None, f"{name}\n({unit})" if j == 0 else None, None)
    axes[0][0].legend(frameon=False, fontsize=8, loc="upper left")
    fig.suptitle("All key metrics on one page: p50 to p99, round robin vs llm-d EPP (lower is better)",
                 fontsize=13, fontweight="bold", color=C_INK)
    fig.text(0.5, 0.005, "x axis: offered req/s per step. Where a step has fewer than 100 requests, p99 equals "
             "the slowest request.", ha="center", fontsize=8.5, style="italic", color="#5E6773")
    save(fig, "holistic.png")

    # load profile staircase
    secs = run_a.get("step_seconds") or 0
    if secs:
        fig, ax = plt.subplots(figsize=(9, 4))
        xs, ys = [], []
        for k, lv in enumerate(levels):
            xs += [k * secs / 60, (k + 1) * secs / 60]
            ys += [lv, lv]
            ax.text((k + 0.5) * secs / 60, lv, f"{lv:g}", ha="center", va="bottom", fontsize=9, fontweight="bold")
        ax.plot(xs, ys, color=C_EPP, lw=2.5)
        _ax_style(ax, f"Offered load over time: {len(levels)} steps × {secs:g} s (same for both paths)",
                  "Offered req/s", "Minutes into the sweep")
        ax.set_xlim(0, len(levels) * secs / 60)
        ax.set_ylim(0, max(levels) * 1.25)
        save(fig, "load_profile.png")

    # prompt length histogram (baseline run, all successful requests)
    if run_a.get("prompt_tokens") and max(run_a["prompt_tokens"]) - min(run_a["prompt_tokens"]) >= 512:
        _, shares = input_histogram(run_a["prompt_tokens"])
        fig, ax = plt.subplots(figsize=(9, 3.8))
        ax.bar(INPUT_BIN_LABELS, shares, color=C_EPP, width=0.7)
        for i, v in enumerate(shares):
            ax.text(i, v, f"{v:.0%}", ha="center", va="bottom", fontsize=8.5, fontweight="bold")
        _ax_style(ax, "Measured input length distribution (tokens per request)", None, None)
        ax.set_yticks([])
        ax.spines["left"].set_visible(False)
        save(fig, "input_lengths.png")
    return written


# --- deck style charts: native PowerPoint (python-pptx) ------------------------------------------
# These helpers are also imported by the client deck builder so the deck charts and this script
# render from the same code.

PPTX_FONT = 'Red Hat Display'
P_INK, P_GRAY, P_LINE, P_WHITE = '14181F', '5E6773', 'D5DAE1', 'FFFFFF'
P_RR, P_EPP, P_AMBER, P_GREEN = '6B7A90', 'EE0000', 'B7791F', '1A7F4B'


def _rgb(h):
    from pptx.dml.color import RGBColor
    return RGBColor.from_string(h)


def pptx_style_chart(ch, legend=True, size=10):
    from pptx.util import Pt
    from pptx.enum.chart import XL_LEGEND_POSITION
    ch.font.name = PPTX_FONT; ch.font.size = Pt(size); ch.font.color.rgb = _rgb(P_GRAY)
    ch.has_legend = legend
    if legend:
        ch.legend.position = XL_LEGEND_POSITION.BOTTOM; ch.legend.include_in_layout = False
        ch.legend.font.size = Pt(size); ch.legend.font.name = PPTX_FONT
    va = ch.value_axis
    va.has_major_gridlines = True
    va.major_gridlines.format.line.color.rgb = _rgb('E3E7EC'); va.major_gridlines.format.line.width = Pt(0.75)
    va.format.line.fill.background()
    va.tick_labels.font.size = Pt(size); va.tick_labels.font.name = PPTX_FONT
    ca = ch.category_axis
    ca.format.line.color.rgb = _rgb(P_LINE)
    ca.tick_labels.font.size = Pt(size); ca.tick_labels.font.name = PPTX_FONT
    ca.has_major_gridlines = False


def pptx_chart_title(ch, t, size=12):
    from pptx.util import Pt
    ch.has_title = True
    tf = ch.chart_title.text_frame
    tf.text = t
    r = tf.paragraphs[0].runs[0]
    r.font.size = Pt(size); r.font.bold = True; r.font.name = PPTX_FONT; r.font.color.rgb = _rgb(P_INK)


def pptx_axis_title(axis, t, size=10):
    from pptx.util import Pt
    axis.has_title = True
    tf = axis.axis_title.text_frame; tf.text = t
    r = tf.paragraphs[0].runs[0]; r.font.size = Pt(size); r.font.bold = False; r.font.name = PPTX_FONT
    r.font.color.rgb = _rgb(P_GRAY)


def pptx_line_chart(slide, x, y, w, h, cats, series, title=None, ytitle=None, xtitle=None, fmt='#,##0', vmax=None,
                    labels=None):
    """series: dicts with name, vals, color and optional w, dash, labels, lfmt, lpos."""
    from pptx.util import Inches, Pt
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_MARKER_STYLE, XL_LABEL_POSITION
    cd = CategoryChartData(); cd.categories = cats
    for s in series:
        cd.add_series(s['name'], s['vals'])
    gf = slide.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart; pptx_style_chart(ch)
    if title: pptx_chart_title(ch, title)
    if ytitle: pptx_axis_title(ch.value_axis, ytitle)
    if xtitle: pptx_axis_title(ch.category_axis, xtitle)
    ch.value_axis.tick_labels.number_format = fmt; ch.value_axis.tick_labels.number_format_is_linked = False
    if vmax: ch.value_axis.maximum_scale = vmax
    ch.value_axis.minimum_scale = 0
    for i, s in enumerate(series):
        ps = ch.plots[0].series[i]
        ps.smooth = False
        ps.format.line.color.rgb = _rgb(s['color']); ps.format.line.width = Pt(s.get('w', 2.25))
        if s.get('dash'):
            ps.format.line.dash_style = 4
            ps.marker.style = XL_MARKER_STYLE.NONE
        else:
            ps.marker.style = XL_MARKER_STYLE.CIRCLE; ps.marker.size = 7
            ps.marker.format.fill.solid(); ps.marker.format.fill.fore_color.rgb = _rgb(s['color'])
            ps.marker.format.line.color.rgb = _rgb(P_WHITE)
        if s.get('labels'):
            ps.data_labels.show_value = True
            ps.data_labels.number_format = s.get('lfmt', fmt); ps.data_labels.number_format_is_linked = False
            ps.data_labels.font.size = Pt(9); ps.data_labels.font.bold = True; ps.data_labels.font.name = PPTX_FONT
            ps.data_labels.font.color.rgb = _rgb(s['color'])
            ps.data_labels.position = s.get('lpos', XL_LABEL_POSITION.ABOVE)
    return ch


def pptx_column_chart(slide, x, y, w, h, cats, series, title=None, ytitle=None, xtitle=None, fmt='0', legend=True,
                      gap=60, overlap=-10, lfmt=None):
    from pptx.util import Inches, Pt
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
    cd = CategoryChartData(); cd.categories = cats
    for s in series:
        cd.add_series(s['name'], s['vals'])
    gf = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(x), Inches(y), Inches(w), Inches(h), cd)
    ch = gf.chart; pptx_style_chart(ch, legend)
    if title: pptx_chart_title(ch, title)
    if ytitle: pptx_axis_title(ch.value_axis, ytitle)
    if xtitle: pptx_axis_title(ch.category_axis, xtitle)
    ch.value_axis.tick_labels.number_format = fmt; ch.value_axis.tick_labels.number_format_is_linked = False
    ch.value_axis.minimum_scale = 0
    pl = ch.plots[0]; pl.gap_width = gap; pl.overlap = overlap
    for i, s in enumerate(series):
        ps = pl.series[i]; ps.format.fill.solid(); ps.format.fill.fore_color.rgb = _rgb(s['color'])
        ps.invert_if_negative = False
        if s.get('labels', True):
            ps.data_labels.show_value = True
            ps.data_labels.number_format = lfmt or fmt; ps.data_labels.number_format_is_linked = False
            ps.data_labels.font.size = Pt(9); ps.data_labels.font.name = PPTX_FONT; ps.data_labels.font.bold = True
            ps.data_labels.font.color.rgb = _rgb(P_INK)
            ps.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
    return ch


def pptx_staircase(slide, x, y, w, h, rates, secs, title, major=None, labels=True):
    """Offered arrival rate over time for a stepped sweep (XY chart)."""
    from pptx.util import Inches, Pt
    from pptx.chart.data import XyChartData
    from pptx.enum.chart import XL_CHART_TYPE, XL_MARKER_STYLE, XL_LABEL_POSITION
    cd = XyChartData(); ser = cd.add_series('Offered arrival rate')
    for i, r in enumerate(rates):
        ser.add_data_point(i * secs / 60, r); ser.add_data_point((i + 0.5) * secs / 60, r)
        ser.add_data_point((i + 1) * secs / 60, r)
    gf = slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER_LINES_NO_MARKERS, Inches(x), Inches(y), Inches(w),
                                Inches(h), cd)
    ch = gf.chart; pptx_style_chart(ch, legend=False, size=9)
    pptx_chart_title(ch, title, 11)
    ps = ch.plots[0].series[0]
    ps.smooth = False; ps.format.line.color.rgb = _rgb(P_EPP); ps.format.line.width = Pt(2.5)
    ps.marker.style = XL_MARKER_STYLE.NONE
    va, ca = ch.value_axis, ch.category_axis
    va.minimum_scale = 0; va.maximum_scale = max(rates) * 1.25
    ca.minimum_scale = 0; ca.maximum_scale = len(rates) * secs / 60
    ca.major_unit = major or secs / 60
    ca.tick_labels.number_format = '0.#'; ca.tick_labels.number_format_is_linked = False
    va.tick_labels.number_format = '0'; va.tick_labels.number_format_is_linked = False
    pptx_axis_title(va, 'Offered req/s', 9); pptx_axis_title(ca, 'Minutes into the sweep', 9)
    if labels:
        for i, r in enumerate(rates):
            dl = ps.points[3 * i + 1].data_label
            dl.has_text_frame = True
            dl.text_frame.text = f'{r:g}'
            dl.position = XL_LABEL_POSITION.ABOVE
            rr = dl.text_frame.paragraphs[0].runs[0]
            rr.font.size = Pt(8.5); rr.font.bold = True; rr.font.name = PPTX_FONT; rr.font.color.rgb = _rgb(P_INK)
    return ch


def pptx_side_by_side_cell(slide, x, y, w, h, rates, a_rows, b_rows, spec, labels=True):
    """One paired column chart from a SIDE_BY_SIDE spec entry."""
    from pptx.util import Pt
    title, key, scale, f, _cap = spec
    ch = pptx_column_chart(slide, x, y, w, h, [f'{r:g}' for r in rates], [
        {'name': 'Round robin', 'color': P_RR, 'vals': [row_at(a_rows, r)[key] * scale for r in rates], 'labels': labels},
        {'name': 'llm-d EPP', 'color': P_EPP, 'vals': [row_at(b_rows, r)[key] * scale for r in rates], 'labels': labels},
    ], title=title, fmt=f, legend=False, gap=55, overlap=0)
    ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(11)
    ch.font.size = Pt(8)
    for ax in (ch.value_axis, ch.category_axis):
        ax.tick_labels.font.size = Pt(8)
    if labels:
        for ps in ch.plots[0].series:
            ps.data_labels.font.size = Pt(7)
    if key == 'lt3s':
        ch.value_axis.maximum_scale = 1.15
    return ch


def pptx_holistic_cell(slide, x, y, w, h, rates, a_rows, b_rows, key, scale, f):
    """One mini line chart of the holistic grid (key like 'ttft_p90')."""
    from pptx.util import Pt
    ch = pptx_line_chart(slide, x, y, w, h, [f'{r:g}' for r in rates], [
        {'name': 'Round robin', 'color': P_RR, 'vals': [row_at(a_rows, r)[key] * scale for r in rates], 'w': 1.75},
        {'name': 'llm-d EPP', 'color': P_EPP, 'vals': [row_at(b_rows, r)[key] * scale for r in rates], 'w': 1.75},
    ], fmt=f)
    ch.has_legend = False
    ch.font.size = Pt(7)
    for ax in (ch.value_axis, ch.category_axis):
        ax.tick_labels.font.size = Pt(7)
    for ps in ch.plots[0].series:
        ps.marker.size = 4
    return ch


def pptx_input_histogram(slide, x, y, w, h, prompt_tokens, title):
    _, shares = input_histogram(prompt_tokens)
    ch = pptx_column_chart(slide, x, y, w, h, INPUT_BIN_LABELS, [{'name': 'share', 'color': P_EPP, 'vals': shares}],
                           title=title, fmt='0%', legend=False, gap=30, lfmt='0%')
    ch.value_axis.visible = False; ch.value_axis.has_major_gridlines = False
    return ch


def pptx_fix_axis_ids(prs):
    """python-pptx writes negative axis ids; make them positive so strict schema validation passes."""
    ns = '{http://schemas.openxmlformats.org/drawingml/2006/chart}'
    for sl in prs.slides:
        for sh in sl.shapes:
            if sh.has_chart:
                for el in sh.chart._chartSpace.iter(ns + 'axId', ns + 'crossAx'):
                    el.set('val', str(abs(int(el.get('val')))))


def make_pptx(run_a, run_b, out_path, label=''):
    """Write every deck chart type as native, editable PowerPoint charts (one slide each)."""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.enum.chart import XL_LABEL_POSITION
    prs = Presentation(); prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    blank = prs.slide_layouts[6]
    a_rows, b_rows = run_a["rows"], run_b["rows"]
    rates = [r["load"] for r in a_rows]
    cats = [f'{r:g}' for r in rates]

    def slide(title):
        s = prs.slides.add_slide(blank)
        tb = s.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.6))
        p = tb.text_frame.paragraphs[0]; p.text = (label + ' · ' if label else '') + title
        p.runs[0].font.size = Pt(22); p.runs[0].font.bold = True; p.runs[0].font.name = PPTX_FONT
        return s

    s = slide('p95 time to first token by step')
    pptx_line_chart(s, 0.6, 1.2, 12.1, 5.9, cats, [
        {'name': 'Round robin p95', 'color': P_RR, 'vals': [r['ttft_p95'] / 1000 for r in a_rows], 'labels': True,
         'lfmt': '0.0'},
        {'name': 'llm-d EPP p95', 'color': P_EPP, 'vals': [row_at(b_rows, lv)['ttft_p95'] / 1000 for lv in rates],
         'labels': True, 'lfmt': '0.0', 'lpos': XL_LABEL_POSITION.BELOW},
        {'name': '1 s strict SLO', 'color': P_GREEN, 'vals': [SLO_TTFT_MS / 1000] * len(rates), 'dash': True, 'w': 1.5},
        {'name': '3 s client threshold', 'color': P_AMBER, 'vals': [CLIENT_TTFT_MS / 1000] * len(rates), 'dash': True,
         'w': 1.5},
    ], title='p95 time to first token (s)', ytitle='p95 TTFT (s)', xtitle='Offered req/s per step', fmt='0.0')

    s = slide('Median and p95 time to first token by step')
    pptx_line_chart(s, 0.6, 1.2, 12.1, 5.9, cats, [
        {'name': 'Round robin p95', 'color': P_RR, 'vals': [r['ttft_p95'] / 1000 for r in a_rows], 'labels': True,
         'lfmt': '0.00'},
        {'name': 'llm-d EPP p95', 'color': P_EPP, 'vals': [row_at(b_rows, lv)['ttft_p95'] / 1000 for lv in rates],
         'labels': True, 'lfmt': '0.00', 'lpos': XL_LABEL_POSITION.BELOW},
        {'name': 'Round robin median', 'color': 'AAB3BF', 'vals': [r['ttft_p50'] / 1000 for r in a_rows]},
        {'name': 'llm-d EPP median', 'color': 'FF9A9A', 'vals': [row_at(b_rows, lv)['ttft_p50'] / 1000 for lv in rates]},
    ], title='Time to first token (s): median and p95 by step', ytitle='TTFT (s)', xtitle='Offered req/s per step',
        fmt='0.0')

    s = slide('Strict SLO attainment by step')
    pptx_line_chart(s, 0.6, 1.2, 12.1, 5.9, cats, [
        {'name': 'Round robin', 'color': P_RR, 'vals': [r['slo_ok'] / 100 for r in a_rows]},
        {'name': 'llm-d EPP', 'color': P_EPP, 'vals': [row_at(b_rows, lv)['slo_ok'] / 100 for lv in rates],
         'labels': True, 'lfmt': '0%', 'lpos': XL_LABEL_POSITION.ABOVE},
        {'name': f'{SLO_PASS_PCT}% target', 'color': P_GREEN, 'vals': [SLO_PASS_PCT / 100] * len(rates), 'dash': True,
         'w': 1.5},
    ], title=f'SLO attainment (TTFT ≤{SLO_TTFT_MS / 1000:g} s and TPOT ≤{SLO_TPOT_MS} ms)', ytitle='% of requests',
        xtitle='Offered req/s per step', fmt='0%', vmax=1.1)

    s = slide('Side by side: round robin vs llm-d EPP')
    cw, chh = 3.95, 2.75
    for i, spec in enumerate(SIDE_BY_SIDE):
        pptx_side_by_side_cell(s, 0.6 + (i % 3) * (cw + 0.14), 1.2 + (i // 3) * (chh + 0.15), cw, chh, rates, a_rows,
                               b_rows, spec, labels=len(rates) <= 5)

    s = slide('All key metrics on one page: p50 to p99')
    cw, rh = (12.13 - 0.3) / 4, 1.85
    for i, (name, unit, key, scale, f) in enumerate(HOLISTIC_ROWS):
        for j, (pc, sub) in enumerate(HOLISTIC_COLS):
            ch = pptx_holistic_cell(s, 0.6 + j * (cw + 0.1), 1.2 + i * (rh + 0.08), cw, rh, rates, a_rows, b_rows,
                                    f'{key}_{pc}', scale, f)
            pptx_chart_title(ch, f'{name} · {pc} ({unit})', 9)

    if run_a.get("step_seconds"):
        s = slide('Offered load over time')
        secs = run_a["step_seconds"]
        pptx_staircase(s, 0.6, 1.2, 12.1, 5.9, rates, secs, f'{len(rates)} steps × {secs:g} s (same for both paths)',
                       major=secs / 60)
    if run_a.get("prompt_tokens") and max(run_a["prompt_tokens"]) - min(run_a["prompt_tokens"]) >= 512:
        s = slide('Measured input length distribution')
        pptx_input_histogram(s, 0.6, 1.2, 12.1, 5.9, run_a["prompt_tokens"], 'Input tokens per request, share of requests')
    pptx_fix_axis_ids(prs)
    prs.save(out_path)
    return out_path


# --- main ------------------------------------------------------------------------------------------

def write_metrics_json(runs, plain_key, llmd_key, path):
    out = {"definitions": {"slo_ttft_ms": SLO_TTFT_MS, "slo_tpot_ms": SLO_TPOT_MS, "slo_pass_pct": SLO_PASS_PCT,
                           "client_ttft_ms": CLIENT_TTFT_MS,
                           "population": "guidellm statistics; shares over successful requests with "
                                         "first_request_iteration >= benchmark start_time"},
           "baseline": {"file": plain_key, "step_seconds": runs[plain_key]["step_seconds"],
                        "rows": runs[plain_key]["rows"]},
           "epp": {"file": llmd_key, "step_seconds": runs[llmd_key]["step_seconds"], "rows": runs[llmd_key]["rows"]},
           "input_histogram": dict(zip(INPUT_BIN_LABELS, input_histogram(runs[plain_key]["prompt_tokens"])[0])),
           "max_rate_strict_slo": {"baseline": max_users_at_slo(runs[plain_key]["rows"]),
                                   "epp": max_users_at_slo(runs[llmd_key]["rows"])}}
    with open(path, "w") as f:
        json.dump(out, f, indent=1)
    return path


def main(argv):
    flags = {a for a in argv[1:] if a.startswith("--")}
    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    charts_only = "--charts-only" in flags
    want_charts = charts_only or "--charts" in flags
    paths = []
    for arg in args:
        if os.path.isdir(arg):
            found = sorted(glob.glob(os.path.join(arg, "*.json")))
            found = [p for p in found if os.path.basename(p) != "metrics.json"]
            if not found:
                sys.exit(f"no *.json result files in {arg}")
            paths.extend(found)
        else:
            paths.append(arg)

    runs = {os.path.basename(p): load_run(p) for p in paths}
    results = {k: v["rows"] for k, v in runs.items()}
    out_dir = os.path.dirname(os.path.abspath(paths[0]))

    if not charts_only:
        report = ["# Benchmark summary", ""]
        for name, rows in results.items():
            rows_label = display_name(name) if len(results) >= 2 else name
            report.extend(detail_table(f"{rows_label} ({name})", rows))
        if len(results) >= 2:
            report.extend(compare_table(results))
            any_unit = load_unit(next(iter(results.values())))
            max_word = "Max rps @ SLO" if any_unit == "rps" else "Max concurrent users @ SLO"
            report.extend([
                "## Headline", "",
                f"{max_word} (TTFT<={SLO_TTFT_MS}ms, TPOT<={SLO_TPOT_MS}ms, >= {SLO_PASS_PCT}% of requests):", "",
            ] + [f"- {display_name(k)}: **{max_users_at_slo(v)}**" for k, v in results.items()] + [""])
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

    if want_charts:
        if len(runs) < 2:
            sys.exit("--charts needs a baseline and an EPP result file")
        plain_key, llmd_key = order_pair(list(runs.keys()))
        chart_dir = os.path.join(out_dir, "charts")
        os.makedirs(chart_dir, exist_ok=True)
        print(f"written: {write_metrics_json(runs, plain_key, llmd_key, os.path.join(chart_dir, 'metrics.json'))}")
        table_path = os.path.join(chart_dir, "full_results.md")
        with open(table_path, "w") as f:
            f.write("# Full results by load step\n\n"
                    + "\n".join(full_results_table(runs[plain_key]["rows"], runs[llmd_key]["rows"])) + "\n")
        print(f"written: {table_path}")
        try:
            for p in make_chart_pngs(runs[plain_key], runs[llmd_key], chart_dir):
                print(f"written: {p}")
        except ImportError:
            print("note: matplotlib not available — skipped PNG charts")
        if "--pptx" in flags:
            try:
                print(f"written: {make_pptx(runs[plain_key], runs[llmd_key], os.path.join(chart_dir, 'charts.pptx'), os.path.basename(out_dir))}")
            except ImportError:
                print("note: python-pptx not available — skipped charts.pptx (pip install python-pptx)")


if __name__ == "__main__":
    main(sys.argv)

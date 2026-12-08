# Run 20261208-163248 — gpt-oss-20b, 3x g6.xlarge L4 ON-DEMAND, account 869935099076

Cluster rhaii-gptoss (new AWS account created 2026-12-08 after the old account's
teardown). Spot was unavailable all day (UnfulfillableCapacity, verified via ASG
activities) — GPU nodegroup flipped to on-demand at the user's request.

## Files — ALL ARTIFACTS RECOVERED BYTE-EXACT (md5-verified)
- plain-gpt-oss-20b-g6-xlarge.json (44,389,900B) — request-level records
- llmd-gpt-oss-20b-g6-xlarge.json (49,033,000B)
- {plain,llmd}-...csv (216,884 / 216,936B) — summary stats
- comparison.png + summary.md (regenerate: podman run --rm -v "$PWD":/work -w /work
  --entrypoint python quay.io/balki404/guidellm:0.8.1 scripts/compare.py benchmarks/20261208-163248)
- plain phase originally copied into 20261208-155423/ (same cycle); consolidated here.

Both JSON copies needed a tail repair after exec-stream truncation (~0.7MB and
~1.1MB short); repaired from the live pods via `tail -c +N` + remote md5 match.

## Cycle discipline (followed)
1-replica smoke gate PASSED (chatcmpl-b3aaeff3, MARLIN MXFP4, 4.62GiB KV) →
3 replicas → plain → reset (KV clear) → llmd — separate invocations each.

## Headline (SLO: TTFT<=1000ms AND TPOT<=75ms, >=95% of requests)
- **llm-d EPP: 3.0 rps @ SLO vs plain: 2.0 rps (+50%)**
- TTFT p95 @3rps: 752 vs 1001ms; @4rps: 765 vs 1817ms
- TPOT p95 @4rps: 77.8 vs 131.6ms; E2E p95 @4rps: 22.2 vs 35.5s
- llmd carries the SLO advantage without a TPOT penalty at any level
- Error/incomplete counts: 2-127/level per backend (llmd slightly lower) —
  network-window artifact, see RUN_CONTEXT discussion in 20261204-220554.

## Environment notes
- vLLM 0.24.0+rhaiv.16-dda31541, guidellm 0.8.1 (quay.io/balki404/guidellm:0.8.1)
- Load config: user's verbatim constant-rate sweep (0.5-8.0 rps, 180s/level,
  max_concurrency 128, synthetic_text 1536+/-1024 in / 192+/-128 out, seed 42)
- compare.py x-axis auto-labels rps vs users per profile kind (fixed this run)

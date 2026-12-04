# gpt-oss-20b summarization cycle — 2026-12-04/05

## Environment (cluster rhaii-gptoss — DESTROYED after this run)
- AWS us-east-1, eksctl managed, K8s 1.33; 3x g6.xlarge SPOT (L4 24GB, SM89) + 2x m6i.xlarge control
- Serving: Red Hat AI Inference Server on XKS (chart v3.5.4-1795545215), vLLM 0.24.0+rhaiv.16
- Model: openai/gpt-oss-20b (MoE 21B total / 3.6B active, native MXFP4), 3 replicas TP=1
- Engine init evidence: 'MARLIN' Mxfp4 MoE backend; weights 13.8 GiB; KV cache 321,717 tokens
  (= 186 concurrent 1.7K-token avg requests); gpu-mem-util 0.90; max-model-len 32768; max-num-seqs 128
- Load generator: guidellm 0.8.1 (image quay.io/balki404/guidellm:0.8.1), bench pod 2Gi main

## Load config (user-specified, verbatim)
- profile: {"kind":"constant","rate":[0.5,1.0,2.0,3.0,4.0,6.0,8.0],"max_concurrency":128,"rampup_duration":10}
- constraint: kind=max_duration,seconds=180  (per level)
- data: {"kind":"synthetic_text","prompt_tokens":1536,"prompt_tokens_min":256,"prompt_tokens_max":4096,"prompt_tokens_stdev":1024,"output_tokens":192,"output_tokens_min":64,"output_tokens_max":512,"output_tokens_stdev":128}
- seed: kind=static,value=42
- Sequence: plain (round-robin svc) -> KV reset (kill 1 per pod) -> llmd (xKS Istio gateway + EPP)

## Targets
- plain: gpt-oss-20b-plain-roundrobin.llm-inference.svc.cluster.local:8000 (client-side LB)
- llmd: inference-gateway-istio.redhat-ods-applications.svc.cluster.local/llm-inference/gpt-oss-20b

## Files — DATA LOSS DISCLOSURE (2026-12-05 ~01:00)
- plain-gpt-oss-20b-g6-xlarge.csv  **SURVIVED** (216,884B, size-verified): full 405-column
  summary stats (mean/median/percentiles x 11-point ladder) for ALL 7 levels
- plain-stats-extracted.json / plain-summary.md — cleaned recovery of the above
- llmd-gpt-oss-20b-g6-xlarge.{json,csv}  **LOST** — the results sidecar had already exited
  when copying started; execs returned empty streams; bench pods were then removed
- plain-gpt-oss-20b-g6-xlarge.json  **LOST** (per-request records; repeated stream truncations
  under load, then sidecar exit)
- comparison.png / summary.md — NOT produced (needs both backends)
- The llmd side must come from a rerun; the plain capacity profile below is complete.

## Recovered plain-backend capacity profile (3x L4, round-robin vLLM)
| level | ok/err | TTFT mean | p50 | p95 | p99 | TPOT mean | TPOT p95 | E2E mean | E2E p95 |
|---|---|---|---|---|---|---|---|---|---|
| 0.5 rps | 72/13 | 349 | 190 | 648 | 1194 | 21.3 | 28.7 | 4.51 | 7.63 |
| 1.0 rps | 139/30 | 400 | 259 | 720 | 814 | 26.4 | 35.2 | 4.46 | 9.60 |
| 2.0 rps | 280/56 | 443 | 290 | 873 | 1124 | 37.5 | 49.6 | 6.37 | 13.11 |
| 3.0 rps | 406/90 | 505 | 331 | 968 | 1242 | 48.9 | 62.8 | 8.46 | 17.77 |
| 4.0 rps | 539/115 | 643 | 397 | 1389 | 1913 | 65.0 | 86.5 | 10.75 | 22.76 |
| 6.0 rps | 772/175 | 920 | 787 | 1972 | 2510 | 98.1 | 128.9 | 16.81 | 36.24 |
| 8.0 rps | 828/182 | 1090 | 961 | 2228 | 2830 | 110.8 | 143.5 | 18.21 | 40.13 |
(ms unless noted; percentiles from the verified 11-point ladder)

## Notes
- gpt-oss emits harmony reasoning tokens before content; output_tokens budget includes reasoning.
- ENVIRONMENT CAVEAT: the worker-node network was unstable during this window (the same
  instability that corrupted file transfers). Errored request counts are high at every level
  (13-182, ~15-18%) and may reflect that instability rather than serving capacity. Successful
  requests' latencies remain usable; treat absolute error rates with suspicion.
- CSV Median column and ladder p50 disagree on this dataset (level0: 305 vs 190ms) — treat
  p50 with care; the tail percentiles (p95/p99) are consistent.
- Transfers over kubectl exec die under benchmark load / after ~60s; kubectl cp unusable
  (no tar in the hardened UBI image) -> chunked tail|head copies with md5 verification
  (lib.sh copy_from_pod, commit history).
- The bench pods were deleted before the llmd artifacts could be recovered. Root cause chain:
  sidecar exit after main completion -> empty exec streams -> pod deletion in the success path.

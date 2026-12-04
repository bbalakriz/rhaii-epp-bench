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

## Files
- {plain,llmd}-gpt-oss-20b-g6-xlarge.json  (request-level records; md5-verified copies)
- {plain,llmd}-gpt-oss-20b-g6-xlarge.csv
- comparison.png / summary.md (charts: TTFT, TPOT, SLO-compliance, E2E; max-rps-@-SLO headline)
- Regenerate charts: podman run --rm -v "$PWD":/work -w /work --entrypoint python quay.io/balki404/guidellm:0.8.1 scripts/compare.py benchmarks/20261204-220554

## Notes
- gpt-oss emits harmony reasoning tokens before content; output_tokens budget includes reasoning.
- Transfers over kubectl exec die under benchmark load / after ~60s -> chunked md5-verified copies (lib.sh).

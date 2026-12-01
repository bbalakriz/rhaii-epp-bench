# hsbc — LLM inference serving + benchmarking on EKS with RHAI

Reference stack that stands up Red Hat AI Inference (RHAI on XKS, RHOAI 3.5.4
operator) on an EKS cluster, serves a vLLM model through the productized KServe
llm-d path (xKS Istio Inference Gateway + EPP endpoint picker), and benchmarks
it with guidellm against a plain round-robin vLLM baseline.

Validated baseline: `benchmarks/run1/` — Qwen2.5-7B-Instruct, 3x g6.xlarge
(L4 24GB, spot), 2025-12-01.

## Layout

    env.sh                     single config source: cluster, release pins, namespaces, bench knobs
    lib.sh                     shared helpers (load_config, render, run/run_sh DRY_RUN, copy_from_pod)
    config/gpu/*.env           GPU sizing: instance type, capacity, nodes, vllm serving args, pod memory
    config/model/*.env         model: name, replicas, vllm model-policy args
    infra/eks-cluster.yaml.tmpl      rendered via envsubst -> rendered/
    infra/rhaii-values.yaml.tmpl     chart values: chart defaults + only our deltas
    manifests/llmisvc.yaml.tmpl      LLMInferenceService (llm-d router/scheduler/gateway)
    manifests/svc-roundrobin.yaml.tmpl   plain ClusterIP svc — the "before" benchmark target
    steps/                     composable, idempotent steps (see Quickstart)
    scripts/compare.py         per-rate TTFT/TPOT/throughput tables + summary.md
    rendered/                  envsubst output (gitignored)
    benchmarks/                results; CSV + summary.md in git, JSONs local (~16MB each)

## Prerequisites

- eksctl, kubectl, helm 3, jq, envsubst (gettext), python3 (summary only)
- AWS credentials for the target account
- registry.redhat.io access: `helm registry login registry.redhat.io`
  (or export RH_REGISTRY_USER / RH_REGISTRY_PASSWORD before steps/20)
- Red Hat pull secret at $PULL_SECRET_PATH (default ~/Downloads/pull-secret.txt)

## Quickstart

Preview everything without touching a cluster, then run for real:

    DRY_RUN=1 ./steps/30-workload.sh     # prints every command it would run

    ./steps/10-cluster.sh                # eksctl cluster (skips if exists) + nvidia device plugin
    ./steps/20-rhaii.sh                  # RHAI on XKS chart; verifies operator rollout + image pins
    ./steps/30-workload.sh               # namespace + pull secret + llmisvc + round-robin svc
    ./steps/40-smoke.sh                  # one chat completion via the gateway
    ./steps/60-scale.sh 3                # ensure GPU nodes are up
    ./steps/50-bench.sh all              # plain + llmd runs (or each separately)
    python3 scripts/compare.py benchmarks/<run-id>
    ./steps/60-scale.sh 0                # park the GPUs

Select a different model / GPU size before any step:

    GPU_PROFILE=g6e-xlarge MODEL_PROFILE=qwen3-32b-fp8 ./steps/30-workload.sh

## Configuration

Three layers, merged in load_config (later wins):

1. `env.sh` — cluster identity, RHAI release pins, namespaces, benchmark knobs
2. `config/gpu/<GPU_PROFILE>.env` — instance type, spot/on-demand, node count,
   vllm serving args (block-size, gpu-memory-utilization, kv-cache-dtype), pod memory
3. `config/model/<MODEL_PROFILE>.env` — model name/id, replicas, model-policy args
   (prefix caching, chunked prefill, batched tokens)

Every resource name (llmisvc, deployment, round-robin service, benchmark
filenames) derives from MODEL_ID, so adding a model/GPU size means adding a
profile file — no template edits.

### Adding a model
Copy any `config/model/*.env`, change MODEL_NAME/MODEL_ID/args. If it needs
more memory than the GPU profile provides, raise POD_MEM_* in a gpu profile or
add a new one. Multi-GPU (TP>1): set GPU_PER_POD=N in the gpu profile and add
`--tensor-parallel-size=N` to the model args; replicas = nodes / N.

### Adding a GPU size
Copy any `config/gpu/*.env`, change GPU_INSTANCE_TYPE / memory knobs.

## Notes

- Release pins (chart + operator + KServe modules + EPP) are sibling builds of
  one 3.5.4 errata in env.sh — bump all or none.
- The errata image overrides flow through chart values (`relatedImages`), not a
  post-install `kubectl set env` patch (unsupported, silently reverted on restart).
  steps/20 verifies the pins landed and prints the old fallback if the chart
  version ever stops wiring them through.
- The storage-initializer `kubectl set image` in steps/30 is carried over from
  the validated run: the llmisvc controller injects its own pinned image; this
  realigns it with the errata build.
- Benchmarks run on spot GPU nodes by default (GPU_SPOT) — fine for demos;
  set false in the gpu profile for stable numbers.
- guidellm targets use verify=false and smoke uses curl -sk — acceptable
  cluster-internal; plug the trust chain in for anything user-facing.
- 90s per rate keeps the demo fast but CIs wide (visible in the run1 JSONs);
  raise BENCH_MAX_DURATION for client-grade numbers.
- run1 JSONs are tracked for history; newer run JSONs are gitignored (CSVs +
  summary.md carry the data).

# vLLM round robin vs llm-d EPP: inference benchmark on EKS

Stands up Red Hat AI Inference on XKS (RHAII 3.5.4 chart and operator) on a disposable EKS cluster,
serves one vLLM model through two request paths, and load tests both with GuideLLM:

- **plain**: vLLM pods behind a Kubernetes ClusterIP Service (kube-proxy round robin, no awareness of
  cache, queue or KV state). This is the baseline.
- **llmd**: the productised path. xKS Istio Inference Gateway → InferencePool, with the llm-d Endpoint
  Picker (EPP) choosing a replica per request using prefix cache, queue depth and KV cache scorers
  (default RHAII weights, no tuning).

Same GPUs, same vLLM flags, same replayed request stream (seed 42). Only the routing changes.

## Results so far

| Run (`benchmarks/…`) | Model and GPUs | Workload and load profile | Headline (EPP vs round robin) |
|---|---|---|---|
| `run1/` (2026-12-01) | Qwen2.5-7B-Instruct · 3× g6.xlarge (L4 24 GB) | RAG style: 25 shared 3,072-token prefixes + 256 unique → 128 out · 0.5→2.5 req/s, 5 × 90 s | p95 TTFT at 2.5 req/s **772 vs 1,650 ms (−53%)**; mean TTFT 35–51% lower at every step |
| `20261202-120418/` | Qwen3.8-27B-FP8 · 3× g6e.xlarge (L40S 48 GB) | Same RAG style workload and profile | p95 TTFT at 2.5 req/s **5.4 vs 16.6 s (−67%)**; requests over 3 s 22.9% vs 45.8% |
| `20261208-163248/` | gpt-oss-20b · 3× g6.xlarge (L4 24 GB), on demand | Summarisation: unique 256–4,096-token prompts → 64–512 out · 0.5→8 req/s, 7 × 180 s, ≤128 in flight | Highest rate meeting the strict SLO **3.0 vs 2.0 req/s (+50%)**; p95 TTFT at 4 req/s 765 vs 1,817 ms |

Strict SLO: ≥95% of requests with TTFT ≤1 s and time per output token (TPOT) ≤75 ms.

Read with care:
- 3 GPUs and 90–180 s steps: directional evidence, not a capacity certification.
- run1 never saturated; nothing exceeded 3 s on either path.
- In `20261208-163248`, 14% (round robin) and 17% (EPP) of requests failed with a gpt-oss output format
  (harmony) parsing error from vLLM. That is not a routing fault; latency figures use successful
  requests only. At 6–8 req/s the 128-in-flight client cap binds, so those steps compare the paths at
  the cap, not at the nominal rate. Details: `benchmarks/20261208-163248/RUN_CONTEXT.md`.

Every number above can be regenerated from the result JSONs with `scripts/compare.py` (see
[Analysing results](#analysing-results)). Full per-step tables: `benchmarks/<run>/charts/full_results.md`.

## Prerequisites

    brew install awscli eksctl kubernetes-cli helm jq gettext python3 podman   # macOS
    aws sts get-caller-identity                    # AWS credentials work
    helm registry login registry.redhat.io         # RHAII chart pull (or export RH_REGISTRY_USER / RH_REGISTRY_PASSWORD)
    ls pull-secret.txt                             # Red Hat pull secret in the repo root (gitignored; or export PULL_SECRET_PATH)

`gettext` provides `envsubst`, which renders the templates. `podman` is only needed to run
`scripts/compare.py` inside the GuideLLM image; a local Python with matplotlib works too.

## Run it end to end

The defaults in `env.sh` reproduce the gpt-oss-20b summarisation run. Override any scalar per
invocation (`VAR=value ./steps/…`) or export it for the session:

    export CLUSTER_NAME=rhaii-gptoss GPU_PROFILE=g6-xlarge MODEL_PROFILE=gpt-oss-20b   # = the defaults

Preview first if you like. With `DRY_RUN=1` every step prints what it would run and touches nothing:

    DRY_RUN=1 ./steps/10-cluster.sh

Then, in order:

| Step | Time | What it does |
|---|---|---|
| `./steps/10-cluster.sh` | ~20 min | eksctl cluster (skipped if it exists): 2× m6i.xlarge CPU pool + GPU pool; NVIDIA device plugin; lists allocatable GPUs per node |
| `kubectl config current-context` | | eksctl switched your kubeconfig to the new cluster; check it |
| `./steps/20-rhaii.sh` | 10–15 min | RHAII chart with the errata image pins (`relatedImages`); waits for the operator; prints the operator env so you can confirm the pins |
| `./steps/30-workload.sh` | 5–20 min | namespace, pull secret, `LLMInferenceService` (gateway route + EPP), round robin Service; realigns the storage initializer image |
| `./steps/40-smoke.sh` | seconds | one chat completion through the gateway; expect JSON containing `"content"` |
| `./steps/50-bench.sh all` | ~50 min (defaults) | plain sweep → cache reset → llmd sweep, into one `benchmarks/<RUN_ID>/` |
| `python3 scripts/compare.py benchmarks/<RUN_ID> --charts` | seconds | tables, figure, metrics and charts (see below) |
| `./steps/60-scale.sh 0` | | park the GPU pool; GPU billing stops |
| `./steps/90-teardown.sh` | 10–15 min | delete the cluster, nodegroups and VPC stack |

Model pods for large models can take 10–20 minutes to become Ready (image pull, model download, load);
step 40 fails fast with a hint until they are.

## Benchmarking

### `steps/50-bench.sh <plain|llmd|reset|all>`

- `plain`: GuideLLM against `https://<MODEL_ID>-plain-roundrobin.llm-inference.svc.cluster.local:8000`.
- `llmd`: GuideLLM against `https://inference-gateway-istio.redhat-ods-applications.svc.cluster.local/llm-inference/<MODEL_ID>`.
- `reset`: clears the vLLM KV and prefix caches by restarting each engine container (the model stays
  on disk), then waits for Ready. Run it between the two paths so neither starts warm.
- `all`: `plain`, `reset`, `llmd` in one go (the default).

Each run uses a bench pod (`manifests/bench-pod.yaml.tmpl`): the GuideLLM container writes results to
a shared `emptyDir` and a sidecar keeps the pod alive so the artifacts can be copied out with a size
check. Results land in `benchmarks/<RUN_ID>/<backend>-<MODEL_ID>-<GPU_PROFILE>.{json,csv}`.

`RUN_ID` defaults to the current time (`YYYYMMDD-HHMMSS`) **per invocation**. When you run the phases
separately, pin it, or the two paths end up in different folders:

    export RUN_ID=$(date +%Y%m%d-%H%M%S)
    ./steps/50-bench.sh plain && ./steps/50-bench.sh reset && ./steps/50-bench.sh llmd

If GuideLLM exits non-zero the bench pod is kept for inspection:
`kubectl logs bench-plain -n llm-inference -c main`.

### Load model

GuideLLM's `constant` profile runs a **stepped, open loop sweep**. Each step holds a fixed arrival rate
for `BENCH_MAX_DURATION` seconds, and requests keep arriving on schedule however slowly earlier ones
complete, as real users do. When a path runs out of capacity, queues and TTFT grow, which is the
behaviour under test. A closed loop test (a fixed number of users, each waiting for an answer before
sending the next) slows itself down and hides those queues. Plotting latency per step shows the knee:
the highest rate a path sustains before latency climbs.

### Workload presets

**Summarisation (default in `env.sh`, used for `20261208-163248`):**

| Knob | Value |
|---|---|
| `BENCH_PROFILE_JSON` | `{"kind":"constant","rate":[0.5,1.0,2.0,3.0,4.0,6.0,8.0],"max_concurrency":128,"rampup_duration":10}` |
| `BENCH_MAX_DURATION` | `180` (seconds per step; mixed request sizes need more samples) |
| `BENCH_DATA_JSON` | synthetic text, prompts 256–4,096 tokens (mean 1,536, σ 1,024), outputs 64–512 (mean 192, σ 128) |
| `BENCH_SEED` | `kind=static,value=42` |

The 10 s ramp up avoids an artificial burst at the start of each step. At most 128 requests are in
flight; at high rates that cap, not the nominal rate, limits the load.

**RAG style shared prefix (used for `run1` and `20261202-120418`):**

    BENCH_PROFILE_JSON='{"kind":"constant","rate":[0.5,1.0,1.5,2.0,2.5],"warmup":{"value":10}}' \
    BENCH_DATA_JSON='{"kind":"synthetic_text","prompt_tokens":256,"output_tokens":128,"prefix_buckets":[{"bucket_weight":100,"prefix_count":25,"prefix_tokens":3072}]}' \
    BENCH_MAX_DURATION=90 \
    ./steps/50-bench.sh all

Every request carries one of 25 shared 3,072-token contexts plus a unique 256-token question and a
fixed 128-token answer. 25 contexts over 3 GPUs does not divide evenly, which tests whether the router
can reuse cache without overloading one replica. The first 10 s of each step is a warm up excluded
from GuideLLM's statistics.

## Analysing results

    python3 scripts/compare.py benchmarks/<RUN_ID>                    # summary.md + comparison.png
    python3 scripts/compare.py benchmarks/<RUN_ID> --charts           # + charts/ (metrics, table, PNGs)
    python3 scripts/compare.py benchmarks/<RUN_ID> --charts --pptx    # + charts/charts.pptx (native, editable charts)
    python3 scripts/compare.py benchmarks/<RUN_ID> --charts-only      # charts/ only; leave summary.md and comparison.png alone

Or inside the GuideLLM image (has matplotlib, not python-pptx):

    podman run --rm -v "$PWD":/work -w /work --entrypoint python \
      quay.io/balki404/guidellm:0.8.1 scripts/compare.py benchmarks/<RUN_ID> --charts

Outputs:
- `summary.md`: per-step tables (req/s, output tokens/s, TTFT p50/p95, TPOT p50/p95, end to end p95,
  strict SLO %), TTFT comparison and the highest rate meeting the strict SLO.
- `comparison.png`: 4 panels (TTFT, TPOT, SLO compliance, end to end latency).
- `charts/metrics.json` and `charts/full_results.md`: every per-step metric for both paths.
- `charts/*.png` (and `charts.pptx` with `--pptx`): p95 TTFT with the 1 s and 3 s thresholds, median vs
  p95 TTFT, strict SLO attainment, six side by side bar charts, a p50/p90/p95/p99 grid for TTFT, TPOT
  and end to end latency, the load profile staircase, and the input length histogram when prompt
  lengths vary.

Metric definitions (used identically in tables, charts and the client deck):
- Latency percentiles, means, maxima and throughput are GuideLLM's own per-step statistics over
  successful requests (warm up excluded).
- Per request shares (TTFT over 1 s, TTFT over or within 3 s, strict SLO met) use the same request
  population: successful requests whose first iteration falls after the step's start time.

PNGs need matplotlib; `--pptx` needs `pip install python-pptx`. Without them the script skips that
output with a note.

### What is in git

`.gitignore` excludes `benchmarks/**/*.json`, `*.png`, `*.pptx`, `rendered/` and pull secrets.
- The git record of a run is its CSVs, `summary.md`, `charts/full_results.md` and `RUN_CONTEXT.md`.
- `run1` JSONs and the existing `comparison.png` files were committed before those rules and stay
  tracked.
- Newer result JSONs (16–49 MB each) live only on the machine that ran the benchmark. Keep a copy if
  you want to regenerate charts later.

## Cost and lifecycle

    ./steps/60-scale.sh 0                      # park the GPU pool
    ./steps/60-scale.sh 0 cpu-control-nodes    # optional: park the CPU pool too (RHAII and Istio pods go
                                               #   Pending and recover on wake)
    ./steps/60-scale.sh 3                      # wake the GPU pool (GPU_NODES)
    ./steps/60-scale.sh 2 cpu-control-nodes    # wake the CPU pool
    ./steps/90-teardown.sh [cluster-name]      # delete everything (defaults to $CLUSTER_NAME)

The EKS control plane (~$0.10/hr list) bills while the cluster exists; both pools parked is the
cheapest idle state, teardown the only zero cost one.

`GPU_SPOT` (`true` in both GPU profiles) is applied when `10-cluster.sh` creates the cluster; it does
not change an existing nodegroup. Use `GPU_SPOT=false` on a fresh cluster for on demand capacity
(more stable numbers, higher cost, and the fix when spot capacity is unavailable).

## Configuration

`load_config` (in `lib.sh`) sources three layers; later layers win, and every scalar is an
environment overridable default:

| Layer | File | Owns |
|---|---|---|
| 1 | `env.sh` | cluster name and region, RHAII 3.5.4 errata pins, namespaces, benchmark knobs |
| 2 | `config/gpu/<GPU_PROFILE>.env` | instance type, spot, node counts, hardware dependent vLLM args, pod resources |
| 3 | `config/model/<MODEL_PROFILE>.env` | model name and ID, replicas, model dependent vLLM args |

vLLM args are joined GPU profile first, model profile last, so a model profile can override a GPU
default (for example `--gpu-memory-utilization`).

Profiles in the tree:

- GPU profiles: `g6-xlarge` (1× L4 24 GB per node, the default), `g6e-xlarge` (1× L40S 48 GB per node).
- Model profiles: `gpt-oss-20b` (openai/gpt-oss-20b, MXFP4, the default), `qwen25-7b` (Qwen/Qwen2.5-7B-Instruct).
- Validated pairings: `gpt-oss-20b` + `g6-xlarge` (`20261208-163248`), `qwen25-7b` + `g6-xlarge` (`run1`),
  `qwen38-27b-fp8` + `g6e-xlarge` (`20261202-120418`).

The `qwen38-27b-fp8` profile was removed from the tree; restore it from git when needed:

    git show cff1b31^:config/model/qwen38-27b-fp8.env > config/model/qwen38-27b-fp8.env

Every resource name derives from `MODEL_ID`: the `LLMInferenceService` `<MODEL_ID>`, deployment
`<MODEL_ID>-kserve`, Service `<MODEL_ID>-plain-roundrobin`, result files `<backend>-<MODEL_ID>-<GPU_PROFILE>.*`.
Swapping profiles is therefore enough to benchmark another model or GPU.

- **Add a model:** copy a `config/model/*.env`, set `MODEL_NAME`, `MODEL_ID` and the args.
- **Add a GPU size:** copy a `config/gpu/*.env`, set the instance type and resource knobs.
- **Multi GPU (TP>1):** set `GPU_PER_POD=N` in the GPU profile, add `--tensor-parallel-size=N` to the
  model args, and set replicas to nodes / N. This combination is documented, not tested.

## Troubleshooting

- `helm upgrade … unauthorized`: the registry login expired; rerun `helm registry login registry.redhat.io`.
- Pull secret not found: `export PULL_SECRET_PATH=/path/to/pull-secret.txt`.
- Spot capacity errors (`UnfulfillableCapacity`): retry later, or recreate with `GPU_SPOT=false`.
- Model pods Pending: `kubectl describe pod -n llm-inference`. Usual causes: GPU pool parked or still
  joining (`./steps/60-scale.sh 3`), missing pull secret, storage initializer image mismatch (step 30
  realigns it).
- `ServiceUnavailable: failed to find endpoint candidates`: the vLLM pods are not Ready yet. The
  llmisvc template sets a 30 minute startup probe because the controller default (10 minutes) kills
  anything much above 7B during first load.
- Swapping models on a fully occupied GPU pool wedges the rollout (the surge pod needs a free GPU):
  `kubectl scale deployment <MODEL_ID>-kserve -n llm-inference --replicas=0`, then back to `$MODEL_REPLICAS`.
- Engine init OOM or sizing errors on big or hybrid models: model args override GPU args; JSON in
  `--hf-overrides` needs backslash escaped quotes (the KServe wrapper evals the args); hybrid
  (gated delta net) models need `--max-num-seqs` below the available Mamba block count.
- Bench pod failed: it is kept; `kubectl logs bench-<plain|llmd> -n llm-inference -c main`, then delete it.
- Step 20 shows other images than the `env.sh` pins: the chart did not pass `relatedImages` through.
  The step prints a `kubectl set env` fallback; treat it as temporary, because the operator reverts it
  on restart.

## Repo map

    env.sh                          cluster, RHAII errata pins, namespaces, benchmark knobs
    lib.sh                          load_config, DRY_RUN wrappers, template render with placeholder checks,
                                    size checked copy from pod
    config/gpu/*.env, config/model/*.env   the files you edit to change GPU or model
    infra/*.tmpl, manifests/*.tmpl  envsubst templates, rendered into rendered/ (gitignored)
    steps/10-cluster … 60-scale     composable steps; rerunnable (create or apply semantics)
    steps/90-teardown.sh            delete the cluster
    images/guidellm/Containerfile   UBI9 GuideLLM 0.8.1 image (quay.io/balki404/guidellm:0.8.1), with matplotlib
    scripts/compare.py              result JSONs → summary.md, comparison.png, charts/ (metrics, PNGs, PPTX)
    benchmarks/<run>/               per run artifacts (see Results so far)

## Notes

- Release pins (chart, operator, KServe modules, storage initializer, EPP) are sibling builds of one
  3.5.4 errata, defined together in `env.sh`; bump all or none.
- Errata image overrides flow through chart values (`relatedImages`), not a post install
  `kubectl set env` patch, which the operator reverts.
- GuideLLM targets use `verify=false` and the smoke test uses `curl -sk`. Acceptable inside the
  cluster; configure the trust chain for anything user facing.

# env.sh — single source of configuration for the llm-inference benchmark stack.
# Sourced by every step (via lib.sh load_config). Everything is overridable:
#   CLUSTER_NAME=bench-1 GPU_PROFILE=g6e-xlarge ./steps/30-workload.sh
# Nothing in this file executes.

# --- cluster -----------------------------------------------------------------
# The active benchmark cluster. Clusters are disposable; bump this when a new
# one is created (10-cluster.sh) and tear the old one down (90-teardown.sh).
CLUSTER_NAME="${CLUSTER_NAME:-rhaii-gptoss}"
CLUSTER_REGION="${CLUSTER_REGION:-us-east-1}"   # us-west-2 also viable for GPU capacity
K8S_VERSION="${K8S_VERSION:-1.33}"              # RHAII 3.5 requires Kubernetes 1.33+

# CPU control pool (RHAI operator, Istio/Sail, cert-manager, KServe & llm-d EPP)
CPU_NODEGROUP_NAME="${CPU_NODEGROUP_NAME:-cpu-control-nodes}"
CPU_NODES_DESIRED="${CPU_NODES_DESIRED:-2}"
CPU_NODES_MIN="${CPU_NODES_MIN:-2}"
CPU_NODES_MAX="${CPU_NODES_MAX:-3}"

# --- RHAI on XKS release pins ------------------------------------------------
# Sibling builds of ONE 3.5.4 errata: chart, operator, KServe modules and the
# llm-d endpoint picker move together — bump all of them (or none) per errata.
# Tags kept for parity with the validated run; prefer digest pins for production.
RHAII_CHART_VERSION="${RHAII_CHART_VERSION:-v3.5.4-1795545215}"
RHAII_CHART_REF="oci://registry.redhat.io/rhai/rhai-on-xks-chart:${RHAII_CHART_VERSION}"
RHAII_OPERATOR_IMAGE="${RHAII_OPERATOR_IMAGE:-registry.redhat.io/rhoai/odh-rhel9-operator:v3.5.4-1795415587}"
RHAII_KSERVE_MODULE_IMAGE="${RHAII_KSERVE_MODULE_IMAGE:-registry.redhat.io/rhoai/odh-kserve-module-operator-rhel9:v3.5.4-1795110401}"
RHAII_LLMISVC_CONTROLLER_IMAGE="${RHAII_LLMISVC_CONTROLLER_IMAGE:-registry.redhat.io/rhoai/odh-kserve-llmisvc-controller-rhel9:v3.5.4-1795110401}"
RHAII_STORAGE_INITIALIZER_IMAGE="${RHAII_STORAGE_INITIALIZER_IMAGE:-registry.redhat.io/rhoai/odh-kserve-storage-initializer-rhel9:v3.5.4-1795110401}"
RHAII_EPP_IMAGE="${RHAII_EPP_IMAGE:-registry.redhat.io/rhoai/odh-llm-d-router-endpoint-picker-rhel9:v3.5.4-1795069769}"

# --- registry auth (OCI chart pull) -------------------------------------------
# If unset, steps assume a prior interactive: helm registry login registry.redhat.io
RH_REGISTRY_USER="${RH_REGISTRY_USER:-}"
RH_REGISTRY_PASSWORD="${RH_REGISTRY_PASSWORD:-}"

# --- secrets -------------------------------------------------------------------
# Repo-local copy is what the steps read (macOS TCC blocks this agent from
# ~/Downloads). Keep it in sync with your master copy; gitignored either way.
PULL_SECRET_PATH="${PULL_SECRET_PATH:-$PWD/pull-secret.txt}"
PULL_SECRET_NAME="${PULL_SECRET_NAME:-rhai-pull-secret}"

# --- namespaces -----------------------------------------------------------------
NS_WORKLOAD="${NS_WORKLOAD:-llm-inference}"       # model workloads + benchmarks
NS_APPS="${NS_APPS:-redhat-ods-applications}"     # chart-managed; inference gateway lives here
GATEWAY_NS_LABEL="${GATEWAY_NS_LABEL:-inference-gateway-access=true}"

# --- active profiles -------------------------------------------------------------
# GPU sizing -> config/gpu/<name>.env ; model -> config/model/<name>.env
GPU_PROFILE="${GPU_PROFILE:-g6-xlarge}"        # L4 24GB spot — fits gpt-oss-20b MXFP4
MODEL_PROFILE="${MODEL_PROFILE:-gpt-oss-20b}"

# --- benchmark knobs (shared by plain + llmd runs for apples-to-apples) ----------
GUIDELLM_VERSION="${GUIDELLM_VERSION:-0.8.1}"
# UBI9-hardened guidellm image (images/guidellm/Containerfile, podman build
# --platform linux/amd64; public quay repo, no pull secret needed). Used by
# steps/50-bench.sh via manifests/bench-pod.yaml.tmpl.
GUIDELLM_IMAGE="${GUIDELLM_IMAGE:-quay.io/balki404/guidellm:0.8.1}"
# Open loop, stepped constant-rate sweep for the summarization use case (verbatim
# guidellm JSON; override per-invocation if needed, e.g. BENCH_PROFILE_JSON='...').
# Defaults sit in single-quoted *_DEFAULT vars: inside ${VAR:-...} the first "}"
# would end the expansion and leave a stray "}" on any override.
BENCH_PROFILE_JSON_DEFAULT='{"kind":"constant","rate":[0.5,1.0,2.0,3.0,4.0,6.0,8.0],"max_concurrency":128,"rampup_duration":10}'
BENCH_PROFILE_JSON="${BENCH_PROFILE_JSON:-$BENCH_PROFILE_JSON_DEFAULT}"
BENCH_MAX_DURATION="${BENCH_MAX_DURATION:-180}"      # seconds per rate level
# Variable-length summarization docs: ~1536-token prompts (256..4096), ~192-token answers
BENCH_DATA_JSON_DEFAULT='{"kind":"synthetic_text","prompt_tokens":1536,"prompt_tokens_min":256,"prompt_tokens_max":4096,"prompt_tokens_stdev":1024,"output_tokens":192,"output_tokens_min":64,"output_tokens_max":512,"output_tokens_stdev":128}'
BENCH_DATA_JSON="${BENCH_DATA_JSON:-$BENCH_DATA_JSON_DEFAULT}"
BENCH_SEED="${BENCH_SEED:-kind=static,value=42}"

# --- serving -----------------------------------------------------------------------
VLLM_PORT="${VLLM_PORT:-8000}"

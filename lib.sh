# lib.sh — shared helpers for steps/. Sourced, never executed.
# Every step follows this pattern:
#   #!/usr/bin/env bash
#   set -euo pipefail
#   REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
#   source "$REPO_ROOT/lib.sh"
#   load_config

step_header() { printf '\n=== %s ===\n' "$*"; }

require_env() {
  local missing=0 v
  for v in "$@"; do
    if [[ -z "${!v:-}" ]]; then
      echo "ERROR: required config \$${v} is empty (check env.sh / config/)" >&2
      missing=1
    fi
  done
  [[ "$missing" -eq 0 ]] || exit 1
}

require_file() {
  [[ -f "$1" ]] || { echo "ERROR: file not found: $1" >&2; exit 1; }
}

# run / run_sh: with DRY_RUN=1 they print instead of executing, so every step
# can be previewed offline:  DRY_RUN=1 ./steps/30-workload.sh
run() {
  if [[ "${DRY_RUN:-0}" == "1" ]]; then echo "[dry-run] $*"; return 0; fi
  "$@"
}

run_sh() {
  if [[ "${DRY_RUN:-0}" == "1" ]]; then echo "[dry-run] $1"; return 0; fi
  bash -c "$1"
}

# Source env.sh + the active gpu/model profiles; export scalars for envsubst;
# build the YAML args block for the llmisvc template.
load_config() {
  set -a
  # Resolve repo root from lib.sh's own location (lib.sh sits at the repo root).
  REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
  # shellcheck source=env.sh
  source "$REPO_ROOT/env.sh"
  require_file "$REPO_ROOT/config/gpu/${GPU_PROFILE}.env"
  require_file "$REPO_ROOT/config/model/${MODEL_PROFILE}.env"
  # shellcheck source=/dev/null
  source "$REPO_ROOT/config/gpu/${GPU_PROFILE}.env"
  # shellcheck source=/dev/null
  source "$REPO_ROOT/config/model/${MODEL_PROFILE}.env"
  set +a
  VLLM_ARGS_BLOCK="$(vllm_args_block)"
  export VLLM_ARGS_BLOCK
  require_env CLUSTER_NAME CLUSTER_REGION NS_WORKLOAD MODEL_NAME MODEL_ID \
              GPU_INSTANCE_TYPE GPU_NODES POD_MEM_REQUEST POD_MEM_LIMIT \
              RHAII_CHART_REF RHAII_OPERATOR_IMAGE PULL_SECRET_PATH \
              CPU_NODEGROUP_NAME
}

# Join serving args (gpu profile) + model-policy args (model profile) into an
# indented YAML sequence block for the llmisvc template.
# Order matters: gpu args first, model args last — so a model profile can
# override a gpu-profile default (e.g. --gpu-memory-utilization).
# The @+ guard keeps this safe on bash 3.2 under `set -u` if an array is empty.
vllm_args_block() {
  local out="" a
  for a in ${VLLM_GPU_ARGS[@]+"${VLLM_GPU_ARGS[@]}"} \
           ${VLLM_MODEL_ARGS[@]+"${VLLM_MODEL_ARGS[@]}"}; do
    # YAML double-quoted scalar: escape backslashes first, then double quotes.
    # (Args carrying \" survive the KServe wrapper's eval and reach vLLM as ".)
    local esc="${a//\\/\\\\}"
    esc="${esc//\"/\\\"}"
    out+="          - \"${esc}\""$'\n'
  done
  printf '%s' "$out"
}

# render <template> <output> — envsubst the template; fail loudly on any
# placeholder that has no value AND on any placeholder whose variable is not
# defined at all (envsubst silently substitutes undefined vars as empty, which
# once produced an empty --profile and a guidellm usage error).
render() {
  local tmpl="$1" out="$2" var missing=0
  require_file "$tmpl"
  while IFS= read -r var; do
    var="${var#\$\{}"; var="${var%\}}"
    if [[ -z "${!var+x}" ]]; then
      echo "ERROR: $tmpl uses undefined \$$var" >&2
      missing=1
    fi
  done < <(grep -oE '\$\{[A-Z_][A-Z0-9_]*\}' "$tmpl")
  (( missing == 0 )) || exit 1
  mkdir -p "$(dirname "$out")"
  envsubst < "$tmpl" > "$out"
  if grep -qE '\$\{[A-Z_][A-Z0-9_]*\}' "$out"; then
    echo "ERROR: unresolved placeholders in $out:" >&2
    grep -nE '\$\{[A-Z_][A-Z0-9_]*\}' "$out" >&2
    exit 1
  fi
  echo "rendered: $out"
}

# copy_from_pod <ns> <pod> <remote-path> <local-path> [container]
# 4MB-chunked copy via kubectl exec dd — avoids exec failures on the ~16MB
# guidellm result files (mechanism carried over unchanged from the validated run).
# Optional 5th arg targets a specific container (e.g. the bench pod's results
# sidecar, which shares the emptyDir where main wrote the artifacts).
copy_from_pod() {
  local ns="$1" pod="$2" remote="$3" local_path="$4" container="${5:-}"
  local cflag=() remote_size local_size
  [[ -n "$container" ]] && cflag=(-c "$container")
  remote_size=$(kubectl exec -n "$ns" "${cflag[@]}" "$pod" -- wc -c "$remote" 2>/dev/null | awk '{print $1}')
  kubectl exec -n "$ns" "${cflag[@]}" "$pod" -- cat "$remote" > "$local_path" || return 1
  local_size=$(wc -c < "$local_path" | tr -d ' ')
  echo "copied $remote -> $local_path (remote ${remote_size}B, local ${local_size}B)"
  [[ -n "$remote_size" && "$local_size" = "$remote_size" ]] || { echo "SIZE MISMATCH — copy failed"; return 1; }
}

# wait_pod_done <ns> <pod> [timeout_s] — poll until the bench pod finishes.
wait_pod_done() {
  local ns="$1" pod="$2" timeout="${3:-3600}" waited=0 phase=""
  while true; do
    phase=$(kubectl get pod "$pod" -n "$ns" -o jsonpath='{.status.phase}' 2>/dev/null || true)
    case "$phase" in
      Succeeded) echo "pod $pod: Succeeded"; return 0 ;;
      Failed)    echo "pod $pod: Failed (check: kubectl logs $pod -n $ns)" >&2; return 1 ;;
    esac
    waited=$((waited + 30))
    if (( waited >= timeout )); then
      echo "ERROR: timeout waiting for pod $pod (phase=${phase:-unknown})" >&2
      return 1
    fi
    sleep 30
  done
}

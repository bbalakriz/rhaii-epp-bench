#!/usr/bin/env bash
# 50-bench.sh <plain|llmd|all> — headless guidellm run(s) against the chosen
# backend(s), via the hardened image (GUIDELLM_IMAGE) and a rendered bench pod
# (manifests/bench-pod.yaml.tmpl). Results land in benchmarks/$RUN_ID/ as
# <backend>-<model>-<gpu>.{json,csv}. Both backends share the same
# profile/data/seed, so runs stay apples-to-apples.
#   plain: vLLM pods directly via the round-robin ClusterIP service (no router)
#   llmd:  productized xKS Istio gateway + llm-d EPP (prefix + queue + KV aware)
# The bench pod carries a results sidecar sharing an emptyDir: guidellm (main)
# exits when done, the sidecar keeps the pod Running so the exec-based copy
# always has a live container to read from.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config

BACKEND="${1:-all}"
case "$BACKEND" in plain|llmd|all|reset) ;; *)
  echo "usage: $0 <plain|llmd|all|reset>" >&2
  exit 1
  ;;
esac

RUN_ID="${RUN_ID:-$(date +%Y%m%d-%H%M%S)}"
OUTDIR="$REPO_ROOT/benchmarks/${RUN_ID}"
mkdir -p "$OUTDIR"
step_header "benchmark: backend=$BACKEND model=$MODEL_ID gpu=$GPU_PROFILE -> benchmarks/$RUN_ID/"

TARGET_plain="https://${MODEL_ID}-plain-roundrobin.${NS_WORKLOAD}.svc.cluster.local:${VLLM_PORT}"
TARGET_llmd="https://inference-gateway-istio.${NS_APPS}.svc.cluster.local/${NS_WORKLOAD}/${MODEL_ID}"

PROFILE_JSON="$(printf '{"kind":"constant","rate":[%s],"warmup":{"value":%s}}' "$BENCH_RATES" "$BENCH_WARMUP")"
CONSTRAINT="kind=max_duration,seconds=${BENCH_MAX_DURATION}"
DATA_JSON="$(printf '{"kind":"synthetic_text","prompt_tokens":%s,"output_tokens":%s,"prefix_buckets":[{"bucket_weight":%s,"prefix_count":%s,"prefix_tokens":%s}]}' \
  "$BENCH_PROMPT_TOKENS" "$BENCH_OUTPUT_TOKENS" "$BENCH_BUCKET_WEIGHT" "$BENCH_PREFIX_COUNT" "$BENCH_PREFIX_TOKENS")"
SEED="kind=static,value=${BENCH_SEED}"

# optional pull secret for a private GUIDELLM_IMAGE registry (public quay repo: unset)
if [[ -n "${BENCH_PULL_SECRET:-}" ]]; then
  BENCH_PULL_SECRET_BLOCK="imagePullSecrets:
  - name: ${BENCH_PULL_SECRET}"
else
  BENCH_PULL_SECRET_BLOCK=""
fi
export PROFILE_JSON CONSTRAINT DATA_JSON SEED BENCH_PULL_SECRET_BLOCK

run_bench() {
  local backend="$1" target="$2"
  local stem="${backend}-${MODEL_ID}-${GPU_PROFILE}"
  local pod="bench-${backend}"

  BENCH_BACKEND="$backend"
  BENCH_TARGET="$target"
  BENCH_OUTPUT_STEM="$stem"
  export BENCH_BACKEND BENCH_TARGET BENCH_OUTPUT_STEM

  render "$REPO_ROOT/manifests/bench-pod.yaml.tmpl" "$REPO_ROOT/rendered/bench-${backend}.yaml"

  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    echo "[dry-run] kubectl delete pod $pod -n $NS_WORKLOAD --ignore-not-found (pre-clean stale pod)"
    echo "[dry-run] kubectl apply -f $REPO_ROOT/rendered/bench-${backend}.yaml"
    echo "[dry-run] kubectl wait pod/$pod -n $NS_WORKLOAD --for=condition=ready --timeout=300s"
    echo "[dry-run] poll: main container state.terminated.exitCode (pod stays Running via sidecar)"
    echo "[dry-run] copy_from_pod $NS_WORKLOAD $pod /workspace/${stem}.json $OUTDIR/${stem}.json results"
    echo "[dry-run] kubectl exec -c results $pod -- cat /workspace/${stem}.csv > $OUTDIR/${stem}.csv"
    echo "[dry-run] kubectl delete pod $pod -n $NS_WORKLOAD"
    return 0
  fi

  # pre-clean any stale pod with this name (its artifacts, if any, are already
  # copied or unrecoverable — a completed main container cannot be exec'd into)
  run_sh "kubectl delete pod $pod -n $NS_WORKLOAD --ignore-not-found"
  run kubectl apply -f "$REPO_ROOT/rendered/bench-${backend}.yaml"
  run kubectl wait --for=condition=ready "pod/$pod" -n "$NS_WORKLOAD" --timeout=300s

  # wait for the guidellm container to terminate; the sidecar keeps the pod
  # Running, so the copy below always has a live container to read from
  echo "waiting for guidellm to finish (polling main container state)..."
  local waited=0 bench_rc=""
  while true; do
    bench_rc="$(kubectl get pod "$pod" -n "$NS_WORKLOAD" \
      -o jsonpath='{.status.containerStatuses[?(@.name=="main")].state.terminated.exitCode}' 2>/dev/null || true)"
    [[ -n "$bench_rc" ]] && break
    waited=$((waited + 30))
    if (( waited >= 3600 )); then
      echo "ERROR: benchmark did not finish within 60 min - logs: kubectl logs $pod -n $NS_WORKLOAD -c main" >&2
      return 1
    fi
    sleep 30
  done
  echo "guidellm exit code: $bench_rc"

  # report failure BEFORE trying to copy — guidellm may not have written files.
  # KEEP the pod on failure: it holds the logs that explain the exit code.
  if [[ "$bench_rc" != "0" ]]; then
    local reason
    reason="$(kubectl get pod "$pod" -n "$NS_WORKLOAD" \
      -o jsonpath='{.status.containerStatuses[?(@.name=="main")].state.terminated.reason}' 2>/dev/null || true)"
    echo "ERROR: guidellm exited $bench_rc (${reason:-unknown reason}) — pod kept for inspection" >&2
    kubectl logs "$pod" -n "$NS_WORKLOAD" -c main --tail=25 >&2 2>/dev/null || true
    echo "delete with: kubectl delete pod $pod -n $NS_WORKLOAD" >&2
    return 1
  fi

  # artifacts must exist in the shared volume before copying; a missing file
  # with rc=0 means main wrote outside the shared volume — surface it clearly
  run_sh "kubectl exec -n $NS_WORKLOAD $pod -c results -- test -f /workspace/${stem}.json" \
    || { echo "ERROR: $stem.json missing from the shared results volume (check main's logs + volumeMounts)" >&2; return 1; }

  copy_from_pod "$NS_WORKLOAD" "$pod" "/workspace/${stem}.json" "$OUTDIR/${stem}.json" results
  kubectl exec -n "$NS_WORKLOAD" "$pod" -c results -- cat "/workspace/${stem}.csv" > "$OUTDIR/${stem}.csv"
  run kubectl delete pod "$pod" -n "$NS_WORKLOAD"
  echo "results: $OUTDIR/${stem}.json + ${stem}.csv"
}

# clear vLLM KV/prefix caches between backends WITHOUT re-downloading the
# model: kill pid 1 in each workload pod -> the container restarts (the pod's
# model cache from the init phase persists, only engine state is reset), then
# wait for the engines to be Ready again. Matches the run1 methodology, where
# the GPU nodegroup recycle wiped engine state between plain and llmd.
reset_model_cache() {
  step_header "clearing vLLM KV/prefix caches between backends"
  run_sh "for p in \$(kubectl get pods -n $NS_WORKLOAD -l app.kubernetes.io/name=$MODEL_ID -o name); do kubectl exec -n $NS_WORKLOAD \$p -c main -- kill 1 2>/dev/null || true; done"
  if [[ "${DRY_RUN:-0}" != "1" ]]; then sleep 20; fi
  # any pod that ignored SIGTERM (no restart yet) falls back to delete+recreate
  run_sh "kubectl get pods -n $NS_WORKLOAD -l app.kubernetes.io/name=$MODEL_ID --no-headers | awk '\$4+0==0 {print \$1}' | xargs -I{} kubectl delete pod {} -n $NS_WORKLOAD --ignore-not-found"
  echo "waiting for restarted engines to become Ready..."
  run_sh "kubectl get pods -n $NS_WORKLOAD -l app.kubernetes.io/name=$MODEL_ID -o name | xargs -I{} kubectl wait {} -n $NS_WORKLOAD --for=condition=Ready --timeout=900s"
}

case "$BACKEND" in
  plain) run_bench plain "$TARGET_plain" ;;
  llmd)  run_bench llmd  "$TARGET_llmd" ;;
  reset) reset_model_cache ;;
  all)   run_bench plain "$TARGET_plain"
         reset_model_cache
         run_bench llmd  "$TARGET_llmd" ;;
esac

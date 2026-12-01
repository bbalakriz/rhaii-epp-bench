#!/usr/bin/env bash
# 50-bench.sh <plain|llmd|all> — headless guidellm run(s) against the chosen
# backend(s). Results land in benchmarks/$RUN_ID/ as <backend>-<model>-<gpu>.{json,csv}
# Both backends share the same profile/data/seed, so runs stay apples-to-apples.
#   plain: vLLM pods directly via the round-robin ClusterIP service (no router)
#   llmd:  productized xKS Istio gateway + llm-d EPP (prefix + queue + KV aware)
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config

BACKEND="${1:-all}"
case "$BACKEND" in plain|llmd|all) ;; *)
  echo "usage: $0 <plain|llmd|all>" >&2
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

run_bench() {
  local backend="$1" target="$2"
  local remote_json="${backend}-${MODEL_ID}-${GPU_PROFILE}.json"
  local remote_csv="${backend}-${MODEL_ID}-${GPU_PROFILE}.csv"
  local pod="bench-${backend}"

  local remote_cmd="pip install -q guidellm==${GUIDELLM_VERSION} && guidellm run \
    --backend 'kind=openai_http,target=${target},model=${MODEL_NAME},verify=false' \
    --profile '${PROFILE_JSON}' \
    --constraint '${CONSTRAINT}' \
    --data '${DATA_JSON}' \
    --seed '${SEED}' \
    --output kind=json,path=/${remote_json} \
    --output kind=csv,path=/${remote_csv}"

  run kubectl run "$pod" -n "$NS_WORKLOAD" \
    --image=python:3.11-slim \
    --restart=Never \
    --command -- bash -c "$remote_cmd"

  if [[ "${DRY_RUN:-0}" == "1" ]]; then
    echo "[dry-run] kubectl wait pod/$pod -n $NS_WORKLOAD --for=condition=ready --timeout=300s"
    echo "[dry-run] wait_pod_done $NS_WORKLOAD $pod (Succeeded/Failed)"
    echo "[dry-run] copy_from_pod $NS_WORKLOAD $pod /${remote_json} $OUTDIR/${remote_json}"
    echo "[dry-run] kubectl exec $pod -- cat /${remote_csv} > $OUTDIR/${remote_csv}"
    echo "[dry-run] kubectl delete pod $pod -n $NS_WORKLOAD --ignore-not-found"
    return 0
  fi

  kubectl wait --for=condition=ready "pod/$pod" -n "$NS_WORKLOAD" --timeout=300s
  wait_pod_done "$NS_WORKLOAD" "$pod"
  copy_from_pod "$NS_WORKLOAD" "$pod" "/${remote_json}" "$OUTDIR/${remote_json}"
  kubectl exec -n "$NS_WORKLOAD" "$pod" -- cat "/${remote_csv}" > "$OUTDIR/${remote_csv}"
  kubectl delete pod "$pod" -n "$NS_WORKLOAD" --ignore-not-found
  echo "results: $OUTDIR/${remote_json} + ${remote_csv}"
}

case "$BACKEND" in
  plain) run_bench plain "$TARGET_plain" ;;
  llmd)  run_bench llmd  "$TARGET_llmd" ;;
  all)   run_bench plain "$TARGET_plain"
         run_bench llmd  "$TARGET_llmd" ;;
esac

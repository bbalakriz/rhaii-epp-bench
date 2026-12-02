#!/usr/bin/env bash
# 40-smoke.sh — one chat completion through the productized gateway path.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config
require_env BENCH_PROMPT MODEL_MAX_TOKENS
step_header "smoke test: $MODEL_ID via llmisvc gateway"

# fail fast with an actionable message when the workload pods are not Ready yet
# (big models take 10-20 min on first deploy: image pull + download + shard load)
if [[ "${DRY_RUN:-0}" != "1" ]]; then
  READY="$(kubectl get llmisvc "$MODEL_ID" -n "$NS_WORKLOAD" \
    -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
  if [[ "$READY" != "True" ]]; then
    echo "llmisvc $MODEL_ID is not Ready yet (status=${READY:-unknown}) - the vLLM pods are"
    echo "most likely still pulling/loading the model. Current state:"
    kubectl get pods -n "$NS_WORKLOAD"
    echo "watch with: kubectl get pods -n $NS_WORKLOAD -w   then rerun this step"
    echo "(if pods keep restarting: kubectl describe pod -n $NS_WORKLOAD -> probe kills;"
    echo " the llmisvc template carries a 30-min startupProbe override for this)"
    exit 1
  fi
fi

if [[ "${DRY_RUN:-0}" == "1" ]]; then
  GATEWAY_URL="https://<from: kubectl get llmisvc $MODEL_ID -n $NS_WORKLOAD -o jsonpath='{.status.url}'>"
else
  GATEWAY_URL="$(kubectl get llmisvc "$MODEL_ID" -n "$NS_WORKLOAD" -o jsonpath='{.status.url}')"
fi
echo "Gateway URL: $GATEWAY_URL"

BODY="$(jq -n --arg model "$MODEL_NAME" --arg prompt "$BENCH_PROMPT" --argjson max_tokens "$MODEL_MAX_TOKENS" \
  '{model: $model, messages: [{role: "user", content: $prompt}], max_tokens: $max_tokens}')"

run curl -sk "${GATEWAY_URL}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d "$BODY"

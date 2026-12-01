#!/usr/bin/env bash
# 40-smoke.sh — one chat completion through the productized gateway path.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config
require_env BENCH_PROMPT MODEL_MAX_TOKENS
step_header "smoke test: $MODEL_ID via llmisvc gateway"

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

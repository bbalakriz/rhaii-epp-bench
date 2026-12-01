#!/usr/bin/env bash
# 30-workload.sh — workload namespace + pull secret + LLMInferenceService and
# plain round-robin service, rendered from the active gpu/model profiles.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config
step_header "workload: $MODEL_NAME as '$MODEL_ID' | gpu profile: $GPU_PROFILE | replicas: $MODEL_REPLICAS"

render "$REPO_ROOT/manifests/llmisvc.yaml.tmpl" "$REPO_ROOT/rendered/llmisvc.yaml"
render "$REPO_ROOT/manifests/svc-roundrobin.yaml.tmpl" "$REPO_ROOT/rendered/svc-roundrobin.yaml"

run_sh "kubectl create namespace $NS_WORKLOAD --dry-run=client -o yaml | kubectl apply -f -"
run kubectl label namespace "$NS_WORKLOAD" "$GATEWAY_NS_LABEL" --overwrite

# propagate the platform pull secret into the workload namespace + default SA
run_sh "kubectl get secret $PULL_SECRET_NAME -n $NS_APPS -o json \
  | jq 'del(.metadata.resourceVersion, .metadata.uid, .metadata.creationTimestamp, .metadata.ownerReferences) | .metadata.namespace = \"$NS_WORKLOAD\"' \
  | kubectl apply -f -"
run_sh "kubectl patch serviceaccount default -n $NS_WORKLOAD -p '{\"imagePullSecrets\": [{\"name\": \"$PULL_SECRET_NAME\"}]}'"

run kubectl apply -f "$REPO_ROOT/rendered/llmisvc.yaml"
run kubectl apply -f "$REPO_ROOT/rendered/svc-roundrobin.yaml"

# Workaround carried from the validated run: the llmisvc controller injects its
# own pinned storage-initializer image; realign it with the errata build.
DEPLOY="${MODEL_ID}-kserve"
if [[ "${DRY_RUN:-0}" == "1" ]]; then
  echo "[dry-run] kubectl set image deployment/$DEPLOY -n $NS_WORKLOAD storage-initializer=$RHAII_STORAGE_INITIALIZER_IMAGE"
else
  echo "waiting for deployment/$DEPLOY to appear..."
  waited=0
  until kubectl get deploy "$DEPLOY" -n "$NS_WORKLOAD" >/dev/null 2>&1; do
    waited=$((waited + 15))
    if (( waited >= 600 )); then
      echo "ERROR: deployment/$DEPLOY not found after 600s (check: kubectl get deploy -n $NS_WORKLOAD)" >&2
      exit 1
    fi
    sleep 15
  done
  kubectl set image "deployment/$DEPLOY" -n "$NS_WORKLOAD" storage-initializer="$RHAII_STORAGE_INITIALIZER_IMAGE"
fi

run_sh "kubectl get llmisvc -n $NS_WORKLOAD"
run_sh "kubectl get pods -n $NS_WORKLOAD -o wide"
run_sh "kubectl get inferencepool,httproute -n $NS_WORKLOAD"

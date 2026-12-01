#!/usr/bin/env bash
# 20-rhaii.sh — install/upgrade RHAI on XKS (chart + pull secret). The errata
# image pins flow through rendered/rhaii-values.yaml (relatedImages), replacing
# the old post-install `kubectl set env` patch on the operator deployment.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config
step_header "RHAII install: $RHAII_CHART_REF"

render "$REPO_ROOT/infra/rhaii-values.yaml.tmpl" "$REPO_ROOT/rendered/rhaii-values.yaml"
require_file "$PULL_SECRET_PATH"

if [[ -n "$RH_REGISTRY_USER" ]]; then
  run helm registry login registry.redhat.io -u "$RH_REGISTRY_USER" -p "$RH_REGISTRY_PASSWORD"
else
  echo "RH_REGISTRY_USER unset - assuming a prior 'helm registry login registry.redhat.io'"
fi

run helm upgrade rhaii "$RHAII_CHART_REF" \
  --install --create-namespace \
  --namespace rhai-gitops \
  -f "$REPO_ROOT/rendered/rhaii-values.yaml" \
  --set-file imagePullSecret.dockerConfigJson="$PULL_SECRET_PATH"

run kubectl rollout status deployment/rhai-operator -n redhat-ods-operator --timeout=600s

# confirm the errata image overrides from values landed on the operator env
ENV_CHECK="kubectl get deploy rhai-operator -n redhat-ods-operator \
  -o jsonpath='{range .spec.template.spec.containers[0].env[*]}{.name}{\"=\"}{.value}{\"\\n\"}{end}' \
  | grep -E 'RELATED_IMAGE_ODH_KSERVE_MODULE_OPERATOR_IMAGE|RELATED_IMAGE_ODH_KSERVE_LLMISVC_CONTROLLER_IMAGE|RELATED_IMAGE_ODH_KSERVE_STORAGE_INITIALIZER_IMAGE|RELATED_IMAGE_ODH_LLM_D_ROUTER_ENDPOINT_PICKER_IMAGE'"
run_sh "$ENV_CHECK"
echo "NOTE: if the four images above are not the env.sh pins, the chart version does not"
echo "wire relatedImages through to the operator env — fall back to: kubectl set env deployment/rhai-operator -n redhat-ods-operator KEY=value (documented in README)"

# informational: platform pods + cloud engine phase
run_sh "for ns in redhat-ods-operator rhai-cloudmanager-system cert-manager istio-system redhat-ods-applications; do echo \"--- \$ns\"; kubectl get pods -n \"\$ns\"; done"
run_sh "kubectl get awskubernetesengines.infrastructure.opendatahub.io default-awskubernetesengine -o jsonpath='{.status.phase}{\"\\n\"}'"

#!/usr/bin/env bash
# 60-scale.sh <nodes> — scale the GPU nodegroup (0 to park, GPU_NODES to run).
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config

NODES="${1:?usage: 60-scale.sh <nodes>  (0 to park, $GPU_NODES to run)}"
step_header "scale $GPU_NODEGROUP_NAME -> $NODES node(s) on $CLUSTER_NAME ($CLUSTER_REGION)"

run eksctl scale nodegroup \
  --cluster="$CLUSTER_NAME" \
  --region="$CLUSTER_REGION" \
  --name="$GPU_NODEGROUP_NAME" \
  --nodes="$NODES" \
  --nodes-min=0 \
  --nodes-max="$GPU_NODES"

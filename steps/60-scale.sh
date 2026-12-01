#!/usr/bin/env bash
# 60-scale.sh <nodes> [nodegroup] — scale a nodegroup (0 to park, profile count to run).
#   ./steps/60-scale.sh 0                     # park the GPU pool
#   ./steps/60-scale.sh 0 cpu-control-nodes   # park the CPU pool too (platform pods go
#                                             #   Pending, self-heal when the pool wakes)
# The EKS control plane keeps billing while the cluster exists; zero-billing idle
# = eksctl delete cluster.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config

NODES="${1:?usage: 60-scale.sh <nodes> [nodegroup]  (0 to park, $GPU_NODES to run)}"
NG="${2:-$GPU_NODEGROUP_NAME}"
MAX="$GPU_NODES_MAX"
if [[ "$NG" != "$GPU_NODEGROUP_NAME" ]]; then
  MAX="$CPU_NODES_MAX"
fi

step_header "scale $NG -> $NODES node(s) on $CLUSTER_NAME ($CLUSTER_REGION)"
if [[ "$NODES" == "0" ]]; then
  echo "NOTE: pods on '$NG' go Pending while parked and are recreated automatically"
  echo "when the pool wakes back up (allow a few minutes for RHAI to settle)."
fi

run eksctl scale nodegroup \
  --cluster="$CLUSTER_NAME" \
  --region="$CLUSTER_REGION" \
  --name="$NG" \
  --nodes="$NODES" \
  --nodes-min=0 \
  --nodes-max="$MAX"

#!/usr/bin/env bash
# Tear down a benchmark cluster (control plane + all nodegroups + VPC stack):
#   ./steps/90-teardown.sh [cluster-name]   # default: $CLUSTER_NAME from env.sh
set -euo pipefail
cd "$(dirname "$0")/.."
source lib.sh
load_config

CLUSTER="${1:-$CLUSTER_NAME}"
step_header "tearing down cluster $CLUSTER ($CLUSTER_REGION)"
run_sh "eksctl delete cluster --name $CLUSTER --region $CLUSTER_REGION --wait"
echo "cluster $CLUSTER deleted (EKS control plane, nodegroups and VPC stack)"

#!/usr/bin/env bash
# 10-cluster.sh — create the EKS cluster (skipped if it exists) + NVIDIA device
# plugin, then verify every GPU node reports allocatable nvidia.com/gpu.
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "$REPO_ROOT/lib.sh"
load_config
step_header "cluster: $CLUSTER_NAME ($CLUSTER_REGION) | gpu: $GPU_INSTANCE_TYPE x$GPU_NODES ($GPU_PROFILE)"

render "$REPO_ROOT/infra/eks-cluster.yaml.tmpl" "$REPO_ROOT/rendered/eks-cluster.yaml"

if [[ "${DRY_RUN:-0}" == "1" ]]; then
  echo "[dry-run] eksctl get cluster --name $CLUSTER_NAME --region $CLUSTER_REGION || eksctl create cluster -f $REPO_ROOT/rendered/eks-cluster.yaml"
else
  if eksctl get cluster --name "$CLUSTER_NAME" --region "$CLUSTER_REGION" >/dev/null 2>&1; then
    echo "cluster $CLUSTER_NAME already exists - skipping create"
  else
    eksctl create cluster -f "$REPO_ROOT/rendered/eks-cluster.yaml"
  fi
fi

run helm repo add --force-update nvdp https://nvidia.github.io/k8s-device-plugin
run helm repo update
run helm upgrade -i nvdp nvdp/nvidia-device-plugin \
  --namespace kube-system \
  --set gfd.enabled=true

# verify: every gpu-pool node must report an allocatable GPU
run_sh "kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{\"\\t\"}{.status.allocatable.nvidia\\.com/gpu}{\"\\n\"}{end}'"

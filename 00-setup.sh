# create the eks cluster
eksctl create cluster -f 01-eks-cluster.yaml

# install the nvidia kubernetes device plugin so pods can schedule nvidia.com/gpu
helm repo add nvdp https://nvidia.github.io/k8s-device-plugin
helm repo update
helm upgrade -i nvdp nvdp/nvidia-device-plugin \
  --namespace kube-system \
  --set gfd.enabled=true

# verify all gpu nodes report an allocatable gpu
kubectl get nodes -o custom-columns=NAME:.metadata.name,GPUS:.status.allocatable."nvidia\.com/gpu"

# install the red hat open data hub operator and the rh-ai operator
helm registry login registry.redhat.io
helm upgrade rhaii oci://registry.redhat.io/rhai/rhai-on-xks-chart:v3.5.4-1795545215 \
  --install --create-namespace \
  --namespace rhai-gitops \
  --reuse-values \
  --set aws.enabled=true \
  --set rhaiOperator.image="registry.redhat.io/rhoai/odh-rhel9-operator:v3.5.4-1795415587" \
  --set aws.cloudManager.image="registry.redhat.io/rhoai/odh-rhel9-operator:v3.5.4-1795415587" \
  --set-file imagePullSecret.dockerConfigJson=/Users/bbalasub/Downloads/pull-secret.txt \
  --set-json 'components.kserve.gateway.allowedRoutes.namespaces={"from":"Selector","selector":{"matchLabels":{"inference-gateway-access":"true"}}}'
&&
kubectl set env deployment/rhai-operator -n redhat-ods-operator \
  RELATED_IMAGE_ODH_KSERVE_MODULE_OPERATOR_IMAGE="registry.redhat.io/rhoai/odh-kserve-module-operator-rhel9:v3.5.4-1795110401" \
  RELATED_IMAGE_ODH_KSERVE_LLMISVC_CONTROLLER_IMAGE="registry.redhat.io/rhoai/odh-kserve-llmisvc-controller-rhel9:v3.5.4-1795110401" \
  RELATED_IMAGE_ODH_KSERVE_STORAGE_INITIALIZER_IMAGE="registry.redhat.io/rhoai/odh-kserve-storage-initializer-rhel9:v3.5.4-1795110401" \
  RELATED_IMAGE_ODH_LLM_D_ROUTER_ENDPOINT_PICKER_IMAGE="registry.redhat.io/rhoai/odh-llm-d-router-endpoint-picker-rhel9:v3.5.4-1795069769" \
  RELATED_IMAGE_ODH_KSERVE_MODULE_OPERATOR_IMAGE="registry.redhat.io/rhoai/odh-kserve-module-operator-rhel9:v3.5.4-1795110401"
  
kubectl rollout status deployment/rhai-operator -n redhat-ods-operator  

# check the status of the pods in the various namespaces and the status of the awskubernetesengine resource
kubectl get pods -n redhat-ods-operator
kubectl get pods -n rhai-cloudmanager-system
kubectl get pods -n cert-manager
kubectl get pods -n istio-system
kubectl get pods -n redhat-ods-applications

kubectl get awskubernetesengines.infrastructure.opendatahub.io \
  default-awskubernetesengine -o jsonpath='{.status.phase}{"\n"}'

# prepare the llm inference namespace after the engine is ready
kubectl create namespace llm-inference
kubectl label namespace llm-inference inference-gateway-access=true
kubectl get secret rhai-pull-secret -n redhat-ods-applications -o json | \
  jq 'del(.metadata.resourceVersion, .metadata.uid, .metadata.creationTimestamp, .metadata.ownerReferences) | .metadata.namespace = "llm-inference"' | \
  kubectl apply -f -

kubectl patch serviceaccount default -n llm-inference \
  -p '{"imagePullSecrets": [{"name": "rhai-pull-secret"}]}'

kubectl apply -f 02-llm-infsvc.yaml
kubectl get llmisvc -n llm-inference -w

 kubectl set image deployment/qwen-kserve \
  -n llm-inference \
  storage-initializer=registry.redhat.io/rhoai/odh-kserve-storage-initializer-rhel9:v3.5.4-1795110401 

kubectl get pods -n llm-inference -o wide
kubectl get inferencepool,httproute -n llm-inference

# test the inference service
export GATEWAY_URL=$(kubectl get llmisvc qwen -n llm-inference -o jsonpath='{.status.url}')
echo "Gateway URL: ${GATEWAY_URL}"

curl -sk "${GATEWAY_URL}/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "Qwen/Qwen2.5-7B-Instruct",
    "messages": [{"role": "user", "content": "Summarize why prefix caching lowers TTFT in 2 sentences."}],
    "max_tokens": 64
  }'


# create a plain round-robin service for vllm pods
# check the labels on the vllm pods (app.kubernetes.io/name: qwen)
kubectl get pods -n llm-inference --show-labels

# create a plain clusterip service targeting the vllm pods directly on port 8000
kubectl apply -f 03-svc-roundrobin.yaml
kubectl run bench -n llm-inference --rm -it --image=python:3.11-slim -- bash

pip install -q guidellm==0.8.1

# run 1 (before): plain blind roundrobin service (no llm-d)
guidellm run \
  --backend 'kind=openai_http,target=https://vllm-plain-roundrobin.llm-inference.svc.cluster.local:8000,model=Qwen/Qwen2.5-7B-Instruct,verify=false' \
  --profile '{"kind":"constant","rate":[0.5,1.0,1.5,2.0,2.5],"warmup":{"value":10}}' \
  --constraint kind=max_duration,seconds=90 \
  --data '{"kind":"synthetic_text","prompt_tokens":256,"output_tokens":128,"prefix_buckets":[{"bucket_weight":100,"prefix_count":25,"prefix_tokens":3072}]}' \
  --seed kind=static,value=42 \
  --output "kind=json,path=/vllm-iter1.json" \
  --output "kind=csv,path=/vllm-iter1.csv"

POD=$(kubectl get po/bench -n llm-inference -o jsonpath='{.metadata.name}')

mkdir -p ./benchmarks/roundrobin && cd ./benchmarks/roundrobin
NS=llm-inference
REMOTE=/vllm-iter1.json
LOCAL=./vllm-iter1.json
CHUNK=4

SIZE=$(kubectl exec -n "$NS" "$POD" -- \
  wc -c "$REMOTE" | awk '{print $1}')

: > "$LOCAL"

CHUNKS=$(((SIZE + CHUNK * 1024 * 1024 - 1) / (CHUNK * 1024 * 1024)))

for ((i=0; i<CHUNKS; i++)); do
  echo "Copying chunk $((i+1))/$CHUNKS"
  kubectl exec -n "$NS" "$POD" -- \
    dd if="$REMOTE" bs=4M skip="$i" count=1 2>/dev/null >> "$LOCAL" || break
done
kubectl exec -n llm-inference "$POD" -- cat /vllm-iter1.csv > ./vllm-iter1.csv

# scale down the gpu nodegroup to 0 nodes to save cost
eksctl scale nodegroup \
  --cluster=rhaii-eks \
  --region=us-east-1 \
  --name=gpu-nodes \
  --nodes=0 --nodes-min=0

# scale up the gpu nodegroup to 3 nodes to run the productized xks istio gateway and llm-d epp
 eksctl scale nodegroup \
  --cluster=rhaii-eks \
  --region=us-east-1 \
  --name=gpu-nodes \
  --nodes=3 \
  --nodes-max=3

# run 2 (after): productized xks istio gateway and llm-d epp (prefix and queue aware)

kubectl get svc -A -l gateway.networking.k8s.io/gateway-name # and get the cluster ip of the istio gateway service (inference-gateway-istio)
guidellm run \
  --backend "kind=openai_http,target=https://inference-gateway-istio.redhat-ods-applications.svc.cluster.local/llm-inference/qwen,model=Qwen/Qwen2.5-7B-Instruct,verify=false" \
  --profile '{"kind":"constant","rate":[0.5,1.0,1.5,2.0,2.5],"warmup":{"value":10}}' \
  --constraint kind=max_duration,seconds=90 \
  --data '{"kind":"synthetic_text","prompt_tokens":256,"output_tokens":128,"prefix_buckets":[{"bucket_weight":100,"prefix_count":25,"prefix_tokens":3072}]}' \
  --seed kind=static,value=42 \
  --output "kind=json,path=/llmd-iter1.json" \
  --output "kind=csv,path=/llmd-iter1.csv"

POD=$(kubectl get po/bench -n llm-inference \
  -o jsonpath='{.metadata.name}')

# copy the benchmarks.json file from the pod to the local machine in chunks of 4MB to avoid memory issues
NS=llm-inference
REMOTE=/llmd-iter1.json
LOCAL=./llmd-iter1.json
CHUNK=4

SIZE=$(kubectl exec -n "$NS" "$POD" -- \
  wc -c "$REMOTE" | awk '{print $1}')

: > "$LOCAL"

CHUNKS=$(((SIZE + CHUNK * 1024 * 1024 - 1) / (CHUNK * 1024 * 1024)))

for ((i=0; i<CHUNKS; i++)); do
  echo "Copying chunk $((i+1))/$CHUNKS"
  kubectl exec -n "$NS" "$POD" -- \
    dd if="$REMOTE" bs=4M skip="$i" count=1 2>/dev/null >> "$LOCAL" || break
done
#copy the benchmarks.csv file from the pod to the local machine
kubectl exec -n llm-inference "$POD" -- cat /llmd-iter1.csv > ./llmd-iter1.csv
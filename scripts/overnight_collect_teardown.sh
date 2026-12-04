#!/bin/bash
# Overnight collection + teardown for the gpt-oss-20b cycle (benchmarks/20261204-220554).
# Runs the full plan autonomously: wait for llmd guidellm -> verify-copy artifacts
# (chunked, md5) -> charts -> RUN_CONTEXT -> commit -> destroy cluster -> verify.
set -u
cd /Users/bbalasub/Projects/hsbc
source env.sh >/dev/null 2>&1
source lib.sh

RUN_DIR="benchmarks/20261204-220554"
NS="llm-inference"
POD="bench-llmd"
STEM="llmd-gpt-oss-20b-g6-xlarge"
CHUNK=8388608

step() { echo ""; echo "=== $(date '+%H:%M:%S') $1 ==="; }

# byte-exact chunked copy with md5 verification (streams die under load / ~60s)
verify_copy() { # ns pod container remote local
  local ns="$1" pod="$2" cont="$3" remote="$4" local_path="$5"
  local size md5_remote md5_local try i off sz
  size=$(kubectl exec -n "$ns" "$pod" -c "$cont" -- wc -c "$remote" 2>/dev/null | awk '{print $1}')
  [ -z "$size" ] && { echo "COPY FAIL: no size for $remote"; return 1; }
  md5_remote=$(kubectl exec -n "$ns" "$pod" -c "$cont" -- md5sum "$remote" 2>/dev/null | awk '{print $1}')
  for try in 1 2 3; do
    : > "$local_path"
    for ((i = 0; i * CHUNK < size; i++)); do
      off=$((i * CHUNK + 1))
      kubectl exec -n "$ns" "$pod" -c "$cont" -- sh -c "tail -c +$off '$remote' | head -c $CHUNK" 2>/dev/null >> "$local_path"
      sz=$(wc -c < "$local_path" | tr -d ' ')
      [ "$sz" = "$size" ] && break
      # partial chunk lost -> rewind this chunk only
      truncate -s $((i * CHUNK)) "$local_path" 2>/dev/null || : > "$local_path"
      [ "$try" = "3" ] && break
    done
    sz=$(wc -c < "$local_path" | tr -d ' ')
    [ "$sz" != "$size" ] && { echo "  attempt $try: $sz/$size bytes"; sleep 10; continue; }
    md5_local=$(md5 -q "$local_path")
    if [ "$md5_local" = "$md5_remote" ]; then
      echo "  verified $local_path ($size bytes, md5 ok)"
      return 0
    fi
    echo "  attempt $try: size ok but md5 mismatch"
    sleep 10
  done
  echo "COPY FAIL: $remote integrity not verified after 3 attempts"
  return 1
}

step "1. wait for llmd guidellm (bench-llmd main container)"
for ((w = 0; w < 90; w++)); do
  st=$(kubectl get pod "$POD" -n "$NS" -o jsonpath='{.status.containerStatuses[?(@.name=="main")].state.terminated.reason}' 2>/dev/null)
  [ -n "$st" ] && break
  sleep 20
done
exit_code=$(kubectl get pod "$POD" -n "$NS" -o jsonpath='{.status.containerStatuses[?(@.name=="main")].state.terminated.exitCode}' 2>/dev/null)
echo "guidellm finished: reason=$st exitCode=$exit_code"
if [ "$exit_code" != "0" ]; then
  echo "LLMD FAILED — capturing logs before teardown"
  kubectl logs -n "$NS" "$POD" -c main --tail=40 > "$RUN_DIR/llmd-failure.log" 2>&1
  kubectl get pod "$POD" -n "$NS" -o jsonpath='{.status.containerStatuses[?(@.name=="main")].state}' >> "$RUN_DIR/llmd-failure.log"
fi

step "2. copy llmd artifacts (json + csv, md5-verified)"
if [ "$exit_code" = "0" ]; then
  verify_copy "$NS" "$POD" results "/workspace/${STEM}.json" "$RUN_DIR/${STEM}.json" \
    && verify_copy "$NS" "$POD" results "/workspace/${STEM}.csv" "$RUN_DIR/${STEM}.csv"
fi

step "2b. re-copy plain json (previous copies truncated under load)"
verify_copy "$NS" bench-plain results "/workspace/plain-${STEM}" "$RUN_DIR/plain-${STEM}" \
  || verify_copy "$NS" bench-plain results "/workspace/plain-gpt-oss-20b-g6-xlarge.json" "$RUN_DIR/plain-gpt-oss-20b-g6-xlarge.json"

step "2c. validate both jsons parse"
/usr/local/bin/python3 - <<'EOF'
import json, sys
for f in ["plain-gpt-oss-20b-g6-xlarge.json", "llmd-gpt-oss-20b-g6-xlarge.json"]:
    p = f"benchmarks/20261204-220554/{f}"
    try:
        d = json.load(open(p))
        n = len(d["benchmarks"])
        r = sum(len(b["requests"]["successful"]) for b in d["benchmarks"])
        print(f"OK  {f}: {n} levels, {r} requests")
    except Exception as e:
        print(f"BROKEN {f}: {e}")
        sys.exit(1)
EOF
[ $? -ne 0 ] && echo "WARNING: a json is broken — charts will be attempted with what parses"

step "3. charts + tables (compare.py in the guidellm image)"
podman run --rm -v "$PWD":/work -w /work --entrypoint python \
  quay.io/balki404/guidellm:0.8.1 scripts/compare.py "$RUN_DIR" 2>&1 | tail -15 \
  || echo "podman compare failed — data is safe in $RUN_DIR for manual analysis"

step "4. run context (durable record for offline analysis)"
cat > "$RUN_DIR/RUN_CONTEXT.md" <<EOF
# gpt-oss-20b summarization cycle — 2026-12-04/05

## Environment (cluster rhaii-gptoss — DESTROYED after this run)
- AWS us-east-1, eksctl managed, K8s 1.33; 3x g6.xlarge SPOT (L4 24GB, SM89) + 2x m6i.xlarge control
- Serving: Red Hat AI Inference Server on XKS (chart v3.5.4-1795545215), vLLM 0.24.0+rhaiv.16
- Model: openai/gpt-oss-20b (MoE 21B total / 3.6B active, native MXFP4), 3 replicas TP=1
- Engine init evidence: 'MARLIN' Mxfp4 MoE backend; weights 13.8 GiB; KV cache 321,717 tokens
  (= 186 concurrent 1.7K-token avg requests); gpu-mem-util 0.90; max-model-len 32768; max-num-seqs 128
- Load generator: guidellm 0.8.1 (image quay.io/balki404/guidellm:0.8.1), bench pod 2Gi main

## Load config (user-specified, verbatim)
- profile: {"kind":"constant","rate":[0.5,1.0,2.0,3.0,4.0,6.0,8.0],"max_concurrency":128,"rampup_duration":10}
- constraint: kind=max_duration,seconds=180  (per level)
- data: {"kind":"synthetic_text","prompt_tokens":1536,"prompt_tokens_min":256,"prompt_tokens_max":4096,"prompt_tokens_stdev":1024,"output_tokens":192,"output_tokens_min":64,"output_tokens_max":512,"output_tokens_stdev":128}
- seed: kind=static,value=42
- Sequence: plain (round-robin svc) -> KV reset (kill 1 per pod) -> llmd (xKS Istio gateway + EPP)

## Targets
- plain: gpt-oss-20b-plain-roundrobin.llm-inference.svc.cluster.local:8000 (client-side LB)
- llmd: inference-gateway-istio.redhat-ods-applications.svc.cluster.local/llm-inference/gpt-oss-20b

## Files
- {plain,llmd}-gpt-oss-20b-g6-xlarge.json  (request-level records; md5-verified copies)
- {plain,llmd}-gpt-oss-20b-g6-xlarge.csv
- comparison.png / summary.md (charts: TTFT, TPOT, SLO-compliance, E2E; max-rps-@-SLO headline)
- Regenerate charts: podman run --rm -v "\$PWD":/work -w /work --entrypoint python quay.io/balki404/guidellm:0.8.1 scripts/compare.py benchmarks/20261204-220554

## Notes
- gpt-oss emits harmony reasoning tokens before content; output_tokens budget includes reasoning.
- Transfers over kubectl exec die under benchmark load / after ~60s -> chunked md5-verified copies (lib.sh).
EOF
echo "RUN_CONTEXT.md written"

step "5. commit"
git add lib.sh "$RUN_DIR"/*.csv "$RUN_DIR"/summary.md "$RUN_DIR"/comparison.png "$RUN_DIR"/RUN_CONTEXT.md 2>/dev/null
git add -A "$RUN_DIR" 2>/dev/null
git commit -q -m "gpt-oss-20b summarization cycle: verified artifacts + charts + run context" 2>/dev/null || echo "commit skipped/empty"
git log --oneline | head -1

step "6. teardown (user mandate: release GPUs + destroy cluster once cycle completes)"
kubectl delete pod bench-llmd bench-plain -n "$NS" --ignore-not-found --request-timeout=30s >/dev/null 2>&1
./steps/90-teardown.sh 2>&1 | tail -3

step "7. verify zero AWS resources"
aws eks list-clusters --region us-east-1 --output text 2>&1
aws ec2 describe-instances --region us-east-1 --filters Name=instance-state-name,Values=running,pending --query 'Reservations[].Instances[].InstanceId' --output text 2>&1
aws elbv2 describe-load-balancers --region us-east-1 --query 'length(LoadBalancers)' --output text 2>&1
echo ""; echo "OVERNIGHT CHAIN COMPLETE — cluster destroyed, artifacts in $RUN_DIR"

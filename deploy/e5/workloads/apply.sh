#!/bin/sh
# Use with a newly provisioned E5 cluster. Run from any working directory.
set -eu
: "${KUBECONFIG:?export the dedicated E5 kubeconfig path}"
: "${E5_CONTEXT:?set the dedicated E5 kubeconfig context}"
: "${E5_SERVER:?set the server node name}"
: "${E5_TARGET:?set the worker node to stop during the experiment}"
: "${E5_KUBELET_CA_DIR:?set the directory of verified public kubelet CA certificates}"
[ "$E5_SERVER" != "$E5_TARGET" ] || exit 1
cd "$(dirname "$0")/../../.."
k() { kubectl --kubeconfig "$KUBECONFIG" --context "$E5_CONTEXT" "$@"; }

k get nodes "$E5_SERVER" "$E5_TARGET" -o wide
k label node "$E5_SERVER" boutique-e5=monitor
k label node "$E5_TARGET" boutique-e5=target
k taint node "$E5_TARGET" boutique-e5=target:NoSchedule --overwrite

k apply -f deploy/boutique/namespace.yaml
k apply -f deploy/payment-agent.yaml
k -n monitoring create configmap node-agent-serving-ca --from-file="$E5_KUBELET_CA_DIR" \
    --dry-run=client -o yaml | k apply -f -
k apply -k deploy/e5/workloads
k apply -f deploy/node-agent/agent.yaml
k apply -f deploy/product-probe.yaml
k -n monitoring patch deploy/payment-probe --type=strategic --patch-file deploy/paths/sidecar.patch.yaml
k -n boutique patch deploy/checkoutservice --type=strategic --patch-file deploy/paths/sidecar.patch.yaml

k -n monitoring rollout status deployment/collector --timeout=5m
k -n monitoring rollout status deployment/payment-probe --timeout=5m
k -n monitoring rollout status deployment/product-probe --timeout=5m
k -n monitoring rollout status daemonset/node-agent --timeout=5m
k -n boutique wait deployment -l 'app!=loadgenerator' --for=condition=Available --timeout=10m
k -n boutique get pods -o wide

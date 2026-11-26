#!/usr/bin/env bash
# Run from any directory against an explicitly named context.
set -euo pipefail
if (( $# < 2 )); then
  echo "Usage: $0 CONTEXT --all | CONTEXT SERVICE [SERVICE ...]" >&2
  exit 2
fi
ctx=$1
shift
base=$(cd "$(dirname "$0")" && pwd)
catalog=(adservice cartservice checkoutservice currencyservice emailservice frontend paymentservice productcatalogservice recommendationservice shippingservice)
if [[ $1 == --all && $# == 1 ]]; then set -- "${catalog[@]}"; fi
k=(kubectl --context "$ctx" -n boutique)
for service in "$@"; do
  case " ${catalog[*]} " in
    *" $service "*) ;;
    *) echo "Unknown Boutique service: $service" >&2; exit 2 ;;
  esac
  read_sa=$("${k[@]}" get "deployment/$service" -o jsonpath='{.spec.template.spec.serviceAccountName}')
  if [[ $read_sa != "$service" ]]; then
    echo "$service uses an unexpected ServiceAccount: $read_sa" >&2; exit 1
  fi
done
"${k[@]}" apply -f "$base/role.yaml"
for service in "$@"; do
  "${k[@]}" patch "deployment/$service" --type strategic --patch-file "$base/sidecar.patch.yaml"
done
for service in "$@"; do
  "${k[@]}" rollout status "deployment/$service" --timeout=5m
  "${k[@]}" create rolebinding "topology-reader-$service" --role topology-pod-reader \
    --serviceaccount="boutique:$service" --dry-run=client -o yaml | "${k[@]}" apply -f -
done

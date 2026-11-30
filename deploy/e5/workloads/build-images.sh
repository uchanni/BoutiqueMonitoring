#!/bin/sh
# Build the local monitoring images and save the upstream shop images for the ARM64 VMs.
set -eu
: "${E5_IMAGES:?set the absolute path of the Lima shared image directory}"
mkdir -p "$E5_IMAGES"
cd "$(dirname "$0")/../../.."
repo=us-central1-docker.pkg.dev/online-boutique-ci/microservices-demo
set --
for service in adservice cartservice checkoutservice currencyservice emailservice frontend paymentservice productcatalogservice recommendationservice shippingservice; do
    image="$repo/$service:v0.10.7"
    docker pull --platform linux/amd64 "$image"
    set -- "$@" "$image"
done
docker save -o "$E5_IMAGES/boutique-amd64.tar" "$@"
docker pull --platform linux/arm64 redis:alpine
docker save -o "$E5_IMAGES/redis-arm64.tar" redis:alpine

docker build --platform linux/arm64 -t boutique-payment-agent:summary-v1 src/agent
docker build --platform linux/arm64 -t boutique-product-probe:product-v1 -f src/agent/Dockerfile.product src/agent
docker build --platform linux/arm64 -t boutique-node-agent:network-interval-v1 -f src/agent/Dockerfile.node src/agent
docker build --platform linux/arm64 -t boutique-path-agent:l2-multi-v1 -f src/agent/Dockerfile.path src/agent
docker build --platform linux/arm64 -t boutique-payment-collector:network-interval-v1 -f deploy/collector/Dockerfile .
docker save -o "$E5_IMAGES/monitor-arm64.tar" boutique-payment-agent:summary-v1 boutique-node-agent:network-interval-v1 \
    boutique-product-probe:product-v1 boutique-path-agent:l2-multi-v1 boutique-payment-collector:network-interval-v1

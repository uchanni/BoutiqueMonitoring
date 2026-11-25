#!/bin/sh
# The host image directory must be mounted at the same path in all three VMs.
set -eu
: "${LIMA_HOME:?export the dedicated E5 Lima home}"
: "${E5_IMAGES:?set the absolute path of the shared image directory}"
for archive in boutique-amd64.tar redis-arm64.tar monitor-arm64.tar; do
    test -s "$E5_IMAGES/$archive"
done
for node in e5-server e5-worker-a e5-worker-b; do
    for archive in boutique-amd64.tar redis-arm64.tar monitor-arm64.tar; do
        platform=linux/arm64
        [ "$archive" != boutique-amd64.tar ] || platform=linux/amd64
        limactl shell --workdir / "$node" -- sudo k3s ctr -n k8s.io images import \
            --platform "$platform" "$E5_IMAGES/$archive"
    done
done

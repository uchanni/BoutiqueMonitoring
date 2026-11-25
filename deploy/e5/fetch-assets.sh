#!/bin/sh
# Prepare the official macOS/arm64 Lima CLI and Linux/arm64 guest assets outside Git.
set -eu
umask 077
state=${1:?usage: fetch-assets.sh /private/tmp/dedicated-e5-state}
mkdir -p "$state/lima" "$state/bootstrap-assets"
state=$(cd "$state" && pwd)
cd "$state"

fetch() {
    url=$1 file=$2 algo=$3 digest=$4
    if [ -f "$file" ]; then
        printf '%s  %s\n' "$digest" "$file" | shasum -a "$algo" -c -
        return
    fi
    curl -fLsS --retry 2 -C - "$url" -o "$file.part"
    printf '%s  %s\n' "$digest" "$file.part" | shasum -a "$algo" -c -
    mv "$file.part" "$file"
}

lima=https://github.com/lima-vm/lima/releases/download/v1.2.1
k3s=https://github.com/k3s-io/k3s/releases/download/v1.34.1%2Bk3s1
debian=https://cloud.debian.org/images/cloud/bookworm/20261117-2665
fetch "$lima/lima-1.2.1-Darwin-arm64.tar.gz" lima.tgz 256 4c6e20510b456a4e380500096ecce72c18d0ce98548064dc8089797de2290fdc
tar -xzf lima.tgz -C lima
fetch "$debian/debian-12-genericcloud-arm64-20261117-2665.qcow2" debian-12-genericcloud-arm64.qcow2 512 32d67577a3d5631839edb684da1c3b28018c3660285a73368b047321cc530a49f205b042373ff8b5852f6a43df2342014b1dbb260b7cd1289e44a367e699b9b0
fetch "$k3s/k3s-arm64" bootstrap-assets/k3s 256 3888e0f28e16be4de619d652a5a3e4816ae85878a38f914b1830bff3ef7483ff
fetch "$k3s/k3s-airgap-images-arm64.tar.zst" bootstrap-assets/k3s-airgap-images-arm64.tar.zst 256 78380791cb61262b78d61c2b52fd77e0eedde6c0351e53d11e2cfb9034ec5937

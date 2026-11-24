"""Provision the named kind cluster's per-node public kubelet serving CAs."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cluster", required=True)
    parser.add_argument("--kubeconfig", required=True)
    args = parser.parse_args()
    kubectl = ["kubectl", "--kubeconfig", args.kubeconfig, "--context", "kind-" + args.cluster]
    nodes = json.loads(subprocess.check_output(kubectl + ["get", "nodes", "-o", "json"]))["items"]
    bundle = {}
    with tempfile.TemporaryDirectory() as directory:
        leaf = Path(directory) / "leaf.pem"
        ca = Path(directory) / "ca.pem"
        for node in nodes:
            name = node["metadata"]["name"]
            cluster = subprocess.check_output(
                ["docker", "inspect", "--format", '{{ index .Config.Labels "io.x-k8s.kind.cluster" }}', name],
                text=True,
            ).strip()
            if cluster != args.cluster:
                raise SystemExit(f"kind cluster label mismatch for {name}")
            pem = subprocess.check_output(
                ["docker", "exec", name, "cat", "/var/lib/kubelet/pki/kubelet.crt"], text=True
            )
            certs = re.findall(r"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S)
            if len(certs) != 2:
                raise SystemExit(f"expected kind leaf and serving CA for {name}")
            leaf.write_text(certs[0] + "\n")
            ca.write_text(certs[1] + "\n")
            subprocess.run(["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", name,
                            "-CAfile", str(ca), str(leaf)], check=True)
            bundle[name + ".crt"] = ca.read_text()
    manifest = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {
        "name": "node-agent-serving-ca", "namespace": "monitoring"}, "data": bundle}
    subprocess.run(kubectl + ["apply", "-f", "-"], input=json.dumps(manifest), text=True, check=True)


if __name__ == "__main__":
    main()

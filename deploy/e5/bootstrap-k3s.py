"""Bootstrap k3s on the dedicated running E5 VMs. Credentials stay in the E5 state directory."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import time

NODES = ("e5-server", "e5-worker-a", "e5-worker-b")
SETUP = """set -eu
install -d -m 700 /etc/rancher/k3s /var/lib/rancher/k3s/agent/images
cmp -s /mnt/e5-bootstrap/k3s /usr/local/bin/k3s || install -m 755 /mnt/e5-bootstrap/k3s /usr/local/bin/k3s
cp -n /mnt/e5-bootstrap/k3s-airgap-images-arm64.tar.zst /var/lib/rancher/k3s/agent/images/
modprobe overlay
modprobe br_netfilter
printf '%s\\n' 'overlay' 'br_netfilter' >/etc/modules-load.d/e5-k3s.conf
printf '%s\\n' 'net.ipv4.ip_forward=1' 'net.bridge.bridge-nf-call-iptables=1' >/etc/sysctl.d/90-e5-k3s.conf
sysctl -p /etc/sysctl.d/90-e5-k3s.conf
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--routes-only", action="store_true", help="configure guest peer routes only")
    args = parser.parse_args()
    state = args.state.resolve(strict=True)
    env = dict(os.environ, LIMA_HOME=str(state / "vms"))
    lima = state / "lima/bin/limactl"

    def guest(node, *cmd, input=None, capture=False, check=True):
        return subprocess.run([str(lima), "shell", "--workdir", "/", node, "--", *cmd],
                              input=input, capture_output=capture, check=check, env=env)

    def protected(path, data):
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(data)

    ips = {}
    for node in NODES:
        addr = json.loads(guest(node, "ip", "-j", "-4", "addr", "show", "dev", "e5net", capture=True).stdout)
        ips[node] = next(a["local"] for a in addr[0]["addr_info"] if a["scope"] == "global")
    if len(set(ips.values())) != 3:
        raise SystemExit(f"expected three distinct VZ addresses, got {ips}")
    # Apple's vzNAT permits host-to-guest traffic; explicitly route the other guests
    # via their VZ gateway. VXLAN then carries Pod traffic between those addresses.
    for node in NODES:
        routes = json.loads(guest(node, "ip", "-j", "-4", "route", "show", "default", capture=True).stdout)
        gateway = next(r["gateway"] for r in routes if r["dev"] == "e5net")
        cmds = [f"ExecStart=/usr/sbin/ip route replace {ip}/32 via {gateway} dev e5net"
                for peer, ip in ips.items() if peer != node]
        unit = ("[Unit]\nAfter=network-online.target\nWants=network-online.target\n"
                "Before=k3s.service k3s-agent.service\n[Service]\nType=oneshot\nRemainAfterExit=yes\n"
                "ExecStart=/usr/sbin/sysctl -w net.ipv4.conf.e5net.accept_redirects=0\n"
                + "\n".join(cmds) + "\n[Install]\nWantedBy=multi-user.target\n")
        guest(node, "sudo", "sh", "-c", "cat >/etc/systemd/system/e5-vm-routes.service", input=unit.encode())
        guest(node, "sudo", "systemctl", "daemon-reload")
        guest(node, "sudo", "systemctl", "enable", "e5-vm-routes")
        guest(node, "sudo", "systemctl", "restart", "e5-vm-routes")

    if args.routes_only:
        return

    server_ip = ips[NODES[0]]
    for node in NODES:
        guest(node, "sudo", "sh", "-c", SETUP)
        mode = "server" if node == NODES[0] else "agent"
        unit_name = "k3s" if mode == "server" else "k3s-agent"
        flags = f"--node-name {node} --node-ip {ips[node]} --flannel-iface e5net"
        if mode == "server":
            flags += f" --advertise-address {server_ip} --tls-san {server_ip} --flannel-backend vxlan"
            flags += " --disable traefik --disable servicelb --disable metrics-server"
        else:
            token = guest(NODES[0], "sudo", "cat", "/var/lib/rancher/k3s/server/node-token", capture=True).stdout
            guest(node, "sudo", "sh", "-c", "umask 077; cat >/etc/rancher/k3s/e5-join-token", input=token)
            flags += f" --server https://{server_ip}:6443 --token-file /etc/rancher/k3s/e5-join-token"

        unit = f"""[Unit]
Description=E5 Kubernetes {mode}
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
ExecStart=/usr/local/bin/k3s {mode} {flags}
Restart=always
RestartSec=5
KillMode=process
Delegate=yes
LimitNOFILE=1048576
TasksMax=infinity
TimeoutStartSec=240

[Install]
WantedBy=multi-user.target
"""
        path = f"/etc/systemd/system/{unit_name}.service"
        prior = guest(node, "sudo", "cat", path, capture=True, check=False).stdout
        guest(node, "sudo", "sh", "-c", f"cat >{path}", input=unit.encode())
        guest(node, "sudo", "systemctl", "daemon-reload")
        guest(node, "sudo", "systemctl", "enable", unit_name)
        guest(node, "sudo", "systemctl", "restart" if prior and prior != unit.encode() else "start", unit_name)
        print(f"{node}: {ips[node]}, {unit_name} active", flush=True)

    kubeconfig = guest(NODES[0], "sudo", "cat", "/etc/rancher/k3s/k3s.yaml", capture=True).stdout.decode()
    kubeconfig = re.sub(r"(?<=: )default$", "e5-boutique", kubeconfig, flags=re.M)
    kubeconfig = kubeconfig.replace("https://127.0.0.1:6443", f"https://{server_ip}:6443")
    protected(state / "kubeconfig", kubeconfig.encode())
    kubectl = ["kubectl", "--kubeconfig", str(state / "kubeconfig"), "--context", "e5-boutique"]
    for node in NODES:
        for _ in range(30):
            if subprocess.run([*kubectl, "get", "node", node], capture_output=True).returncode == 0:
                break
            time.sleep(2)
        subprocess.run([*kubectl, "wait", "--for=condition=Ready", "node/"+node, "--timeout=180s"], check=True)

    ca_dir = state / "kubelet-ca"
    ca_dir.mkdir(exist_ok=True, mode=0o700)
    ca = guest(NODES[0], "sudo", "cat", "/var/lib/rancher/k3s/server/tls/server-ca.crt", capture=True).stdout
    for node in NODES:
        crt = ca_dir / (node + ".crt")
        # Verify both the chain and the DNS identity expected by the existing node-agent.
        protected(crt, ca)
        subprocess.run(["openssl", "s_client", "-connect", f"{ips[node]}:10250", "-servername", node,
                        "-CAfile", str(crt), "-verify_hostname", node, "-verify_return_error", "-brief"],
                       input=b"", stdout=subprocess.DEVNULL, check=True, timeout=10)
    (state / "addresses.json").write_text(json.dumps(ips, indent=2)+"\n")
    subprocess.run([*kubectl, "get", "nodes", "-o", "wide"], check=True)


if __name__ == "__main__":
    main()

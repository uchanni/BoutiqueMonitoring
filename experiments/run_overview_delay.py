"""Apply a bounded fault to a verified checkout path in the E5 cluster."""
import argparse
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import subprocess
import time


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def output(command):
    return subprocess.check_output(command, text=True, timeout=10).strip()


def wait_for_png(path, seconds, process=None):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file() and path.stat().st_size > 12:
            with path.open("rb") as file:
                file.seek(-8, 2)
                if file.read() == b"IEND\xaeB\x60\x82":
                    return
        if process and process.poll() is not None:
            raise RuntimeError("Traffic control ended before the fault screenshot")
        time.sleep(0.25)
    raise TimeoutError(path)


def run(args):
    kube = ["kubectl", "--kubeconfig", args.kubeconfig, "--context", "e5-boutique", "-n", "boutique"]
    pods = json.loads(output(kube + ["get", "pods", "-l", "app=checkoutservice", "-o", "json"]))
    pod, = [p for p in pods["items"] if not p["metadata"].get("deletionTimestamp") and
            all(c["ready"] for c in p["status"]["containerStatuses"])]
    name, uid = pod["metadata"]["name"], pod["metadata"]["uid"]
    node = pod["spec"]["nodeName"]
    if node not in ("e5-server", "e5-worker-a", "e5-worker-b") or pod["spec"].get("hostNetwork"):
        raise ValueError("Expected a checkout Pod on the dedicated E5 cluster network")
    destination = args.destination
    svc = json.loads(output(kube + ["get", "svc", destination, "-o", "json"]))
    if svc["spec"]["selector"].get("app") != destination or not any(
            p["protocol"] == "TCP" and p["port"] == 50051 for p in svc["spec"]["ports"]):
        raise ValueError("Destination Service selector or port changed")
    ip = str(ipaddress.IPv4Address(svc["spec"]["clusterIP"]))
    vm = [args.limactl, "shell", "--workdir", "/", node, "--", "sudo", "-n"]
    boxes = json.loads(output(vm + ["k3s", "crictl", "pods", "--namespace", "boutique", "--name", name, "-o", "json"]))
    box, = [b for b in boxes["items"] if b["metadata"]["uid"] == uid and b["state"] == "SANDBOX_READY"]
    info = json.loads(output(vm + ["k3s", "crictl", "inspectp", box["id"]]))
    ns, = [n["path"] for n in info["info"]["runtimeSpec"]["linux"]["namespaces"] if n["type"] == "network"]
    if not re.fullmatch(r"/var/run/netns/cni-[0-9a-f-]+", ns) or info["status"]["metadata"]["uid"] != uid:
        raise ValueError("Unexpected checkout sandbox")
    inode = output(vm + ["stat", "-Lc", "%i", ns])
    inside = output(kube + ["exec", name, "-c", "path-probe", "--", "python", "-c",
                            "import os; print(os.stat('/proc/self/ns/net').st_ino)"])
    if inode != inside:
        raise ValueError("Pod and worker namespace identity mismatch")
    ns_name = Path(ns).name
    tc = vm + ["tc", "-n", ns_name]
    def queue():
        return json.loads(output(tc + ["-j", "qdisc", "show", "dev", "eth0"]))
    before = queue()
    if len(before) != 1 or before[0]["kind"] != "noqueue" or output(tc + ["filter","show","dev","eth0","root"]):
        raise RuntimeError("Checkout interface already has traffic control configured")
    blocked = args.experiment == "e4"
    scene = "blocked.png" if blocked else "delay.png"
    queue_args = [ns_name, ip, inode, args.experiment]
    if blocked:
        # The E4 helper rechecks this exact guest hostname before changing the Pod queue.
        expected_host = "lima-" + node
        if output(vm + ["hostname"]) != expected_host:
            raise ValueError("Unexpected Lima guest for the checkout Pod")
        queue_args.append(expected_host)
    folder = args.capture_dir
    multiroute = destination == "shippingservice"
    audit = folder / (f"queue-{args.experiment}.json" if multiroute else "queue.json")
    ready = folder / ("delay-recovered.png" if multiroute and blocked else "normal.png")
    wait_for_png(ready, 180)
    if ((folder / scene).exists() or (folder / "recovered.png").exists() or
            time.time() - ready.stat().st_mtime > 180):
        raise ValueError("Expected a new live normal capture")
    record = dict(context="e5-boutique", node=node, checkout_pod=name, pod_uid=uid, sandbox=box["id"],
                  network_namespace=ns, inode=inode, destination_id=destination, destination_service_ip=ip, port=50051, experiment=args.experiment, before=before)
    if destination == "paymentservice":
        record["payment_service_ip"] = ip
    if blocked:
        record["loss_percent"] = 100
    else:
        record["delay_ms"] = 350
    with audit.open("x") as file:
        json.dump(record, file, indent=2)
    script = Path(__file__).with_name("e3_queue.sh").read_text()
    with subprocess.Popen(vm + ["sh", "-c", script, "overview-queue", *queue_args],
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
        try:
            if not select.select([process.stdout], [], [], 10)[0] or process.stdout.readline().strip() != "READY":
                raise RuntimeError("Fault queue did not become ready")
            record["applied_at"] = now()
            print(args.experiment, "queue applied", record["applied_at"], flush=True)
            record["active"] = queue()
            record["active_filters"] = output(tc + ["filter", "show", "dev", "eth0", "parent", "7e30:"])
            wait_for_png(folder / scene, 70, process)
            record["before_release"] = output(tc + ["-s", "qdisc", "show", "dev", "eth0"])
        finally:
            process.stdin.close()
            process.wait(timeout=115)  # Remote cleanup also has a 110s hard deadline.
            record["after"] = queue()
            record["remaining_root_filters"] = output(tc + ["filter", "show", "dev", "eth0", "root"])
            record["restored_at"] = now()
            audit.write_text(json.dumps(record, indent=2) + "\n")
            if process.returncode or record["after"] != before or record["remaining_root_filters"]:
                raise RuntimeError("Check queue cleanup against saved before/after state")
            print("Original queue restored", record["restored_at"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", required=True)
    parser.add_argument("--limactl", required=True)
    parser.add_argument("--experiment", choices=("e3", "e4"), default="e3")
    parser.add_argument("--destination", choices=("paymentservice", "shippingservice"), default="paymentservice")
    parser.add_argument("--capture-dir", required=True, type=Path)
    args = parser.parse_args()
    if not os.environ.get("LIMA_HOME"):
        parser.error("Set LIMA_HOME to the dedicated E5 VM directory")
    run(args)

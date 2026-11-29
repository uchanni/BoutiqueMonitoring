"""Record the cart server's cgroup v2 counters on the E5 Lima/k3s deployment."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import UUID


def sample(kubeconfig, limactl, lima_home):
    command = ["kubectl", "--context", "e5-boutique", "--kubeconfig", str(kubeconfig),
               "-n", "boutique", "get", "pods", "-l", "app=cartservice", "-o", "json"]
    pods = json.loads(subprocess.check_output(command, timeout=10))["items"]
    active = [pod for pod in pods if not pod["metadata"].get("deletionTimestamp")]
    if len(active) != 1:
        raise ValueError(f"Expected one cart Pod, saw {len(active)}")
    pod = active[0]
    metadata, node = pod["metadata"], pod["spec"]["nodeName"]
    server = next((s for s in pod["status"].get("containerStatuses", []) if s["name"] == "server"), {})
    cid = server.get("containerID", "").removeprefix("containerd://")
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise ValueError("Server container ID unavailable")
    uid = str(UUID(metadata["uid"]))
    directory = (Path("/sys/fs/cgroup/kubepods.slice/kubepods-burstable.slice")
                 / f"kubepods-burstable-pod{uid.replace('-', '_')}.slice" / f"cri-containerd-{cid}.scope")
    fields = ["memory.current", "memory.peak", "memory.max", "memory.events"]
    command = [str(limactl), "shell", "--workdir", "/", node, "--", "sudo", "cat",
               *(str(directory / field) for field in fields)]
    output = subprocess.check_output(command, env={**os.environ, "LIMA_HOME": str(lima_home)},
                                     text=True, timeout=10).splitlines()
    return {"uid": uid, "node": node, "cid": cid, "restarts": server["restartCount"], "ready": server["ready"],
            **dict(zip(fields[:3], map(int, output[:3]))),
            "memory.events": {key: int(count) for key, count in (line.split() for line in output[3:])}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["kubeconfig", "limactl", "lima-home", "out"]:
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=900)
    parser.add_argument("--interval", type=int, default=15)
    args = parser.parse_args()
    if args.interval <= 0 or args.seconds < 0 or args.seconds % args.interval:
        parser.error("Provide a nonnegative duration divisible by the positive interval")
    start = time.monotonic()
    with args.out.open("x", buffering=1) as file:
        for offset in range(0, args.seconds + 1, args.interval):
            time.sleep(max(0, start + offset - time.monotonic()))
            row = {"at": datetime.now(timezone.utc).isoformat()}
            try:
                row.update(sample(args.kubeconfig, args.limactl, args.lima_home))
            except (KeyError, ValueError, OSError, subprocess.SubprocessError) as exc:
                row["error"] = str(exc)
            file.write(json.dumps(row) + "\n")


if __name__ == "__main__":
    main()

"""Stop and restart the existing E5 payment worker while the basic dashboard is recorded."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import time

from observe_e5 import Observer
from run_e1 import now
from run_e5 import MEMBERS, TARGET, identify_instances, list_instances
from run_overview_delay import wait_for_png


def snapshot(reader):
    frame = reader.frame()
    if frame["errors"]:
        raise RuntimeError(frame["errors"])
    return {
        "at": frame["end"],
        "nodes": {r["name"]: r["ready"]["status"] for r in frame["nodes"]},
        "heartbeats": {r["node_id"]: {"status": r["status"], "last_at": r["last_heartbeat_at"]}
                       for r in frame["node_state"]["nodes"]},
        "payment": frame["payment_state"]["status"],
        "payment_pods": [p for p in frame["boutique_pods"] if p["service"] == "paymentservice"],
        "endpoints": frame["payment_endpoints"],
        "monitoring": [{k:p[k] for k in ("uid","service","node","ready")} for p in frame["monitoring_pods"]
                       if p["service"] in ("collector","payment-probe") and not p["deleted_at"]],
    }


def run(args):
    folder = args.capture_dir
    state = args.state.resolve(strict=True)
    home = (state / "vms").resolve(strict=True)
    if home == (Path.home() / ".lima").resolve():
        raise ValueError("Use the dedicated E5 VM directory")
    lima = str((state / "lima/bin/limactl").resolve(strict=True))
    env = dict(os.environ, LIMA_HOME=str(home))
    reader = Observer(["kubectl", "--context", "e5-boutique", "--kubeconfig", str(state / "kubeconfig")])
    wait_for_png(folder / "normal.png", 240)
    if time.time() - (folder / "normal.png").stat().st_mtime > 180:
        raise ValueError("Expected this run's normal screenshot")
    before = identify_instances(lima, env, reader)
    initial = snapshot(reader)
    assert all(initial["nodes"][n] == "True" and initial["heartbeats"][n]["status"] == "HEALTHY" for n in MEMBERS)
    pod, = initial["payment_pods"]
    assert not pod["deleted_at"] and pod["node"] == TARGET and pod["ready"] == "True" and initial["payment"] == "UP"
    monitor = {p["service"]: p for p in initial["monitoring"]}
    assert all(monitor[s]["ready"] == "True" and monitor[s]["node"] != TARGET for s in ("collector","payment-probe"))
    audit = folder / "cluster.json"
    data = dict(context="e5-boutique", worker=TARGET, before=before, initial=initial, times={}, observations=[])
    with audit.open("x") as f:
        json.dump(data, f, indent=2)

    def save():
        tmp = audit.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n")
        tmp.replace(audit)

    def mark(key):
        data["times"][key] = now()
        print(key, data["times"][key], flush=True)
        save()

    def power(action):
        subprocess.run([lima, action, "--tty=false", TARGET], env=env,
                       check=True, timeout=360 if action == "start" else 100)

    try:
        mark("stop_requested")
        power("stop")
        data["stopped"] = list_instances(lima, env)
        assert data["stopped"][TARGET]["status"] == "Stopped"
        assert all(data["stopped"][n]["status"] == "Running" for n in MEMBERS if n != TARGET)
        mark("stopped_confirmed")
        deadline = time.monotonic() + 85
        while time.monotonic() < deadline:
            data["observations"].append(snapshot(reader))
            save()
            if (folder / "stopped.png").is_file():
                if "stopped_screen" not in data["times"]:
                    mark("stopped_screen")
                    deadline = min(deadline, time.monotonic() + 42)
                if (folder / "payment-impact.png").is_file():
                    break
            time.sleep(2)
    finally:
        # Keep the start attempt independent of capture, API, or evidence-write failures.
        data["times"]["start_requested"] = now()
        power("start")
        data["running"] = list_instances(lima, env)
        assert data["running"][TARGET]["status"] == "Running"
        mark("running_confirmed")
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        frame = snapshot(reader)
        data["observations"].append(frame)
        save()
        if (frame["payment"] == "UP" and all(frame["nodes"][n] == "True" and
                frame["heartbeats"][n]["status"] == "HEALTHY" for n in MEMBERS) and
                any(p["ready"] == "True" and not p["deleted_at"] for p in frame["payment_pods"])):
            break
        time.sleep(3)
    else:
        raise TimeoutError("Check worker and payment recovery")
    data["after"] = identify_instances(lima, env, reader)
    for n in MEMBERS:
        assert all(data["after"][n][k] == before[n][k] for k in ("dir","machine_id","node_uid"))
        assert (data["after"][n]["boot_id"] != before[n]["boot_id"]) == (n == TARGET)
    data["final"] = frame
    mark("recovery_confirmed")
    assert (folder / "stopped.png").is_file(), "Worker restored, but stop scene was not recorded"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, required=True)
    p.add_argument("--capture-dir", type=Path, required=True)
    if not __debug__:
        p.error("Run with identity and state assertions enabled")
    run(p.parse_args())

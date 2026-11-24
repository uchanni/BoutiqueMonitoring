"""Run one bounded E1 trial against the Online Boutique deployment in a local kind cluster."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
import shutil
import sys
from pathlib import Path
import re
import signal
import socket
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
TARGET = "frontend"
CONTROL = "paymentservice"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def measure_cpu(kube, node):
    summary = kube("get", "--raw", "/api/v1/nodes/" + node + "/proxy/stats/summary")
    return [dict(pod=p["podRef"], container=c["name"], start_time=c.get("startTime"), cpu=c.get("cpu"))
            for p in summary["pods"] if p["podRef"]["namespace"] == "boutique"
            for c in p["containers"] if c["name"] == "server" and
            p["podRef"]["name"].startswith((TARGET+"-", CONTROL+"-"))]


def stop_process(process):
    if process.poll() is None:
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def forward(args, namespace, service, local, remote, cleanup):
    # Refuse an occupied port before opening the forward; it may serve another app.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", local))
    proc = subprocess.Popen([*args, "-n", namespace, "port-forward", "--address=127.0.0.1",
                             "svc/" + service, f"{local}:{remote}"], stdout=subprocess.DEVNULL)
    cleanup.callback(stop_process, proc)
    for _ in range(30):
        if proc.poll() is not None:
            raise RuntimeError(f"{service} port-forward exited with {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", local), timeout=0.2):
                return proc
        except OSError:
            time.sleep(0.2)
    raise TimeoutError(f"{service} port-forward did not become ready")


def run(run_id, context, args, frontend_port, collector_port, ensure_collector, check_only):
    static_url = f"http://127.0.0.1:{frontend_port}/static/styles/bot.css"
    collector_url = f"http://127.0.0.1:{collector_port}"
    ab = shutil.which("ab")
    if ab is None:
        raise SystemExit("ApacheBench (ab) is required")

    def kube(*options):
        return json.loads(subprocess.check_output([*args, *options], timeout=8))

    def api(route):
        ensure_collector()
        proxy = "/api/v1/namespaces/monitoring/services/collector/proxy/api/v1/"
        return kube("get", "--raw", proxy + route)

    out = ROOT / "evidence/experiments" / run_id
    screens = ROOT / "evidence/dashboard" / run_id
    if not check_only and ((out / "timeline.jsonl").exists() or (screens / "normal.json").exists()):
        raise SystemExit("This run ID already has execution evidence")

    def save(name, value):
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def append(name, **value):
        with (out / name).open("a") as handle:
            print(json.dumps(dict(at=now(), **value), ensure_ascii=False), file=handle)

    def timeline(action, **fields):
        append("timeline.jsonl", action=action, **fields)

    def observe(phase):
        state = api("cpu-state")
        append("states.jsonl", phase=phase, state=state)
        append("kubelet.jsonl", phase=phase, containers=measure_cpu(kube, node))
        return state

    pods = kube("-n", "boutique", "get", "pods", "-l", "app in (frontend,paymentservice)", "-o", "json")
    deployed = [dict(uid=p["metadata"]["uid"], name=p["metadata"]["name"], app=p["metadata"]["labels"]["app"],
                     node=p["spec"]["nodeName"], limits=c["resources"]["limits"], container=c["name"],
                     image=c["image"], ready=s["ready"], started=s.get("state"))
                for p in pods["items"] for c in p["spec"]["containers"] for s in p["status"]["containerStatuses"]
                if c["name"] == s["name"] == "server"]
    assert {d["app"] for d in deployed if d["ready"]} == {TARGET, CONTROL}
    target, = [d for d in deployed if d["app"]==TARGET]
    node = target["node"]
    assert target["limits"]["cpu"] == "200m"
    deadline = time.monotonic() + 65
    while True:
        state = api("cpu-state")
        normal_uids = {c["pod_uid"] for c in state["containers"] if c["container_name"]=="server"
                       and c["status"]=="NORMAL" and c["utilization_pct"] is not None}
        if all(dep["uid"] in normal_uids for dep in deployed):
            break
        if time.monotonic() >= deadline:
            raise RuntimeError("No fresh simultaneous target/control baseline")
        time.sleep(2)
    for dep in deployed:
        row, = [c for c in state["containers"] if c["pod_uid"]==dep["uid"] and c["container_name"]=="server"]
        assert row["cpu_limit_cores"] > 0 and row["utilization_pct"] is not None and row["status"]=="NORMAL", row
        if dep["app"] == TARGET:
            assert row["cpu_limit_cores"] == 0.2 and not any(e["pod_uid"]==dep["uid"] and not e["recovered_at"] for e in state["events"])
    with urlopen(static_url, timeout=3) as response:
        assert response.status == 200 and response.headers.get_content_type() == "text/css"
    if check_only:
        print(f"Ready: {context}, {len(deployed)} containers, frontend and Collector on {frontend_port}/{collector_port}")
        return
    out.mkdir(parents=True, exist_ok=True)
    save("deployment.json", dict(at=now(), context=context, containers=deployed))
    order=json.loads(subprocess.check_output([sys.executable, str(ROOT/"deploy/normal_order.py"), "--port", str(frontend_port)], timeout=70))
    assert order["order_id"] and order["http_status"]["/cart/checkout"] == 200
    save("normal-order.json", order)
    save("run-plan.json", dict(run_id=run_id, context=context, target="frontend/server",
                               control="paymentservice/server", baseline_s=30, max_connections=8,
                               max_requests=75000, max_duration_s=115, recovery_window_s=180,
                               expected_open="3 distinct consecutive CPU observations >=80%",
                               expected_recovery="2 distinct consecutive CPU observations <70%"))
    start = now()
    save("initial-pay-node.json",dict(at=start,payment=api("payment-state"),nodes=api("resources/latest")["nodes"]))
    timeline("baseline-start", order_id=order["order_id"])
    with ExitStack() as cleanup:
        capture_log = cleanup.enter_context((out/"capture.log").open("w"))
        capture = subprocess.Popen(["node", str(ROOT/"src/dashboard/capture_e1.cjs"), "--url", collector_url,
                                    "--run", run_id, "--stage", "all", "--timeout-s", "200"],
                                   cwd=ROOT, stdout=capture_log,stderr=subprocess.STDOUT)
        cleanup.callback(stop_process, capture)
        began = time.monotonic()
        while True:
            observe("normal")
            if time.monotonic()-began >= 30 and (screens/"normal.png").exists():
                break
            if capture.poll() is not None or time.monotonic()-began > 85:
                raise RuntimeError("Normal screen unavailable; see capture.log")
            time.sleep(3)
        # Non-configurable static path on the local forward; ApacheBench has its own
        # count, duration and connection bounds even if the enclosing process exits.
        command = [ab, "-k", "-l", "-s", "3", "-c", "8", "-t", "115", "-n", "75000", static_url]
        benchlog = cleanup.enter_context((out/"http-benchmark.log").open("w"))
        timeline("T1", path="/static/styles/bot.css", concurrency=8, duration_cap_s=115, count_cap=75000)
        bench = subprocess.Popen(command, stdout=benchlog, stderr=subprocess.STDOUT)
        cleanup.callback(stop_process, bench)
        began=time.monotonic()
        failed=0
        try:
            reason="request limit reached"
            while bench.poll() is None:
                observe("requests")
                if (screens/"warn.png").exists():
                    reason="WARN captured"
                    break
                if capture.poll() is not None:
                    reason="capture stopped"
                    break
                if time.monotonic()-began >= 110:
                    reason="time limit"
                    break
                try:
                    with urlopen(static_url,timeout=2) as response:
                        failed = 0 if response.status==200 else failed+1
                except OSError:
                    failed+=1
                if failed>=2:
                    reason="two failed status checks"
                    break
                time.sleep(2)
        finally:
            stop_process(bench)
            timeline("T3", reason=reason, exit_code=bench.returncode)
        event_phase = (screens/"warn.png").exists()
        period = 180 if event_phase else 45
        began = time.monotonic()
        while time.monotonic()-began < period:
            observe("after")
            if (screens/"recovered.png").exists():
                break
            time.sleep(3)
        end=now()
        timeline("observation-end")
        save("cpu-history.json", api("cpu-history?"+urlencode(dict(start=start,end=end))))
        save("final-state.json", api("cpu-state"))
        save("final-pay-node.json",dict(at=now(),payment=api("payment-state"),nodes=api("resources/latest")["nodes"]))
        print("Recorded",run_id,start,end,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--context", default=os.getenv("E1_CONTEXT"), help="dedicated local kind context")
    parser.add_argument("--kubeconfig", default=os.getenv("KUBECONFIG"))
    parser.add_argument("--frontend-port", type=int, default=int(os.getenv("E1_FRONTEND_PORT","12791")))
    parser.add_argument("--collector-port", type=int, default=int(os.getenv("E1_COLLECTOR_PORT","12792")))
    parser.add_argument("--check-only", action="store_true", help="verify setup without placing an order or starting requests")
    options=parser.parse_args()
    name=options.run_id
    if not __debug__:
        parser.error("run without Python -O so precondition checks are active")
    if not options.context:
        parser.error("supply the dedicated local kind --context or E1_CONTEXT")
    if not all(1 <= p <= 65535 for p in [options.frontend_port,options.collector_port]) or options.frontend_port==options.collector_port:
        parser.error("select two different valid loopback ports")
    if not re.fullmatch("e1-live-[0-9]{2}",name):
        parser.error("use e1-live-NN")
    kubectl = ["kubectl", "--context", options.context]
    if options.kubeconfig:
        kubectl.extend(["--kubeconfig", options.kubeconfig])
    with ExitStack() as connections:
        forward(kubectl, "boutique", "frontend", options.frontend_port, 80, connections)
        collector = forward(kubectl, "monitoring", "collector", options.collector_port, 8000, connections)

        def ensure_collector():
            global collector
            if collector.poll() is not None:
                collector = forward(kubectl, "monitoring", "collector", options.collector_port, 8000, connections)

        run(name, options.context, kubectl, options.frontend_port, options.collector_port,
            ensure_collector, options.check_only)

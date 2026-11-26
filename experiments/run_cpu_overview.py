"""Capture one frontend CPU incident on the default dashboard of the E5 lab."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import urlopen

from run_e1 import forward, now, stop_process


REQUEST_LIMIT = 200_000
DURATION_LIMIT_SECONDS = 95


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def save_history(out, base, record):
    # The VM and the operator host have separate clocks. Bound the original
    # evidence by the Collector responses and the Agent observations they carry.
    scenes = json.loads((out / "capture.json").read_text())["scenes"]
    start = datetime.fromisoformat(scenes["normal"]["summary"]["generated_at"]) - timedelta(seconds=30)
    if "recovered" in scenes:
        final = scenes["recovered"]
        timestamps = [final["incidents"]["generated_at"]] + [
            c["observed_at"] for c in final["cpu_state"]["containers"] if c["observed_at"]]
        end = max(datetime.fromisoformat(t) for t in timestamps) + timedelta(microseconds=1)
    else:
        with urlopen(base + "/api/v1/services/summary", timeout=8) as response:
            end = datetime.fromisoformat(json.load(response)["generated_at"])
    window = {"start": start.isoformat(), "end": end.isoformat()}
    history = []
    for service in ("frontend", "paymentservice"):
        query = urlencode(dict(service_id=service, **window))
        with urlopen(base + "/api/v1/cpu-history?" + query, timeout=12) as response:
            history.extend(json.load(response)["samples"])
    save(out / "cpu-history.json", {"samples": sorted(history, key=lambda row: row["sample_id"])})
    record["cpu_history_window"] = window
    save(out / "timeline.json", record)


def wait_scene(folder, name, capture, timeout, bench=None):
    deadline = time.monotonic() + timeout
    while not (folder / (name + ".png")).is_file():
        if capture.poll() is not None:
            raise RuntimeError(f"Browser exited ({capture.returncode}) before {name}")
        if bench is not None and bench.poll() is not None:
            raise RuntimeError("CPU workload reached its limit before WARN was captured")
        if time.monotonic() >= deadline:
            raise TimeoutError(f"No {name} screenshot within {timeout}s")
        time.sleep(0.25)


def run(args):
    out = args.out.resolve()
    if out.exists():
        raise FileExistsError(out)
    ab = shutil.which("ab")
    if not ab:
        raise RuntimeError("ApacheBench is required")
    kube = ["kubectl", "--kubeconfig", args.kubeconfig, "--context", "e5-boutique"]
    pods = json.loads(subprocess.check_output(
        kube + ["-n", "boutique", "get", "pods", "-l", "app in (frontend,paymentservice)", "-o", "json"],
        timeout=12))
    deployment = []
    for pod in pods["items"]:
        server, = [c for c in pod["spec"]["containers"] if c["name"] == "server"]
        status, = [c for c in pod["status"]["containerStatuses"] if c["name"] == "server"]
        if not status["ready"] or pod["metadata"].get("deletionTimestamp"):
            raise RuntimeError("Target and control must be Ready")
        deployment.append(dict(service_id=pod["metadata"]["labels"]["app"], pod_uid=pod["metadata"]["uid"],
                               node_id=pod["spec"]["nodeName"], cpu_limit=server["resources"]["limits"]["cpu"],
                               container_started_at=status["state"]["running"]["startedAt"]))
    if sorted(d["service_id"] for d in deployment) != ["frontend", "paymentservice"] or not any(
            d["service_id"] == "frontend" and d["cpu_limit"] == "200m" for d in deployment):
        raise RuntimeError("Expected one 200m frontend and one payment control")
    base = f"http://127.0.0.1:{args.collector_port}"
    url = f"http://127.0.0.1:{args.frontend_port}/static/styles/bot.css"
    with ExitStack() as cleanup:
        forward(kube, "boutique", "frontend", args.frontend_port, 80, cleanup)
        forward(kube, "monitoring", "collector", args.collector_port, 8000, cleanup)
        with urlopen(url, timeout=5) as response:
            if response.status != 200 or response.headers.get_content_type() != "text/css":
                raise RuntimeError("Expected the frontend static CSS response")
        record = dict(context="e5-boutique", deployment=deployment, workload_path="/static/styles/bot.css",
                      concurrency=8, request_limit=REQUEST_LIMIT, duration_limit_seconds=DURATION_LIMIT_SECONDS, baseline_at=now())
        capture = subprocess.Popen(["node", str(Path(__file__).with_name("capture_cpu_overview.cjs")),
                                    "--url", base, "--out", str(out)])
        cleanup.callback(stop_process, capture)
        wait_scene(out, "normal", capture, 100)
        save(out / "timeline.json", record)
        try:
            with (out / "benchmark.log").open("w") as log:
                record["load_started_at"] = now()
                bench = subprocess.Popen([ab, "-k", "-l", "-s", "3", "-c", "8", "-t", str(DURATION_LIMIT_SECONDS),
                                          "-n", str(REQUEST_LIMIT), url],
                                         stdout=log, stderr=subprocess.STDOUT)
                try:
                    wait_scene(out, "warn", capture, DURATION_LIMIT_SECONDS, bench)
                    record["stop_reason"] = "WARN captured"
                except Exception as exc:
                    record["stop_reason"] = str(exc)
                    raise
                finally:
                    stop_process(bench)
                    record["load_stopped_at"] = now()
                    record["benchmark_exit_code"] = bench.returncode
                    save(out / "timeline.json", record)
            wait_scene(out, "recovered", capture, 180)
            if capture.wait(timeout=30):
                raise RuntimeError("Browser evidence verification failed")
        finally:
            record["finished_at"] = now()
            save(out / "timeline.json", record)
            save_history(out, base, record)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--kubeconfig", required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--frontend-port", type=int, default=13901)
    cli.add_argument("--collector-port", type=int, default=13902)
    run(cli.parse_args())

"""Observe a single frontend rollout while its original CPU incident remains open in the dedicated kind or E5 lab."""
import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import select
import shutil
from contextlib import ExitStack
import subprocess
import time
import threading
from urllib.parse import urlencode
from urllib.request import urlopen

from run_cpu_overview import DURATION_LIMIT_SECONDS, REQUEST_LIMIT, save, wait_scene
from run_e1 import now, stop_process


def run(args, cleanup):
    folder = args.out.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    scenes = folder / "screen"
    if scenes.exists() or (folder / "timeline.json").exists():
        raise FileExistsError("Choose a fresh evidence directory")
    kube = ["kubectl","--kubeconfig",args.kubeconfig,"--context",args.context,"-n","boutique"]
    base = f"http://127.0.0.1:{args.collector_port}"

    def kube_json(*args):
        return json.loads(subprocess.check_output(kube + [*args,"-o","json"],timeout=15))

    def get(endpoint):
        with urlopen(base + "/api/v1/" + endpoint, timeout=10) as r:
            return json.load(r)

    def inventory():
        pods = kube_json("get","pods","-l","app=frontend")
        return [{"name":p["metadata"]["name"],"uid":p["metadata"]["uid"],"deleting":p["metadata"].get("deletionTimestamp"),
                 "created_at":p["metadata"]["creationTimestamp"],"node":p["spec"]["nodeName"],"ready":any(c["type"]=="Ready" and c["status"]=="True" for c in p["status"]["conditions"]),
                 "containers":[{k:c[k] for k in ("name","image","resources")} for c in p["spec"]["containers"]]} for p in pods["items"]]

    dep = kube_json("get","deployment","frontend")
    old, = inventory()
    server, = [c for c in old["containers"] if c["name"]=="server"]
    assert old["ready"] and not old["deleting"] and dep["spec"]["replicas"] == 1
    assert dep["spec"]["strategy"]["type"] == "RollingUpdate" and server["resources"]["limits"]["cpu"] == "200m"
    forward = subprocess.Popen([*kube,"port-forward","--address=127.0.0.1","pod/"+old["name"],":8080"],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    cleanup.callback(stop_process,forward)
    if not select.select([forward.stdout],[],[],12)[0]:
        raise TimeoutError("Frontend port-forward did not start")
    banner = forward.stdout.readline()
    port = re.search(r"Forwarding from 127\.0\.0\.1:(\d+) -> 8080",banner)
    if not port:
        raise RuntimeError(banner)
    # kubectl writes a line per connection. Drain it for the lifetime of the forward.
    def drain():
        for _ in forward.stdout:
            pass
    threading.Thread(target=drain,daemon=True).start()
    css = f"http://127.0.0.1:{port[1]}/static/styles/bot.css"
    with urlopen(css, timeout=5) as r:
        assert r.status == 200 and r.headers.get_content_type() == "text/css"
    start = get("services/summary")["generated_at"]
    record = dict(context=args.context,old=old,deployment_uid=dep["metadata"]["uid"],before_strategy=dep["spec"]["strategy"],
                  concurrency=8,request_limit=REQUEST_LIMIT,duration_limit_s=DURATION_LIMIT_SECONDS,collector_start=start,baseline_at=now())
    save(folder / "timeline.json", record)
    capture = subprocess.Popen(["node",str(Path(__file__).with_name("capture_cpu_overview.cjs")),"--url",base,
                                "--out",str(scenes),"--replacement","--timeout-s","200"])
    try:
        wait_scene(scenes,"normal",capture,100)
        with (folder/"benchmark.log").open("x") as log:
            record["load_started_at"] = now()
            bench = subprocess.Popen([shutil.which("ab") or "ab","-k","-l","-s","3","-c","8","-t",
                                      str(DURATION_LIMIT_SECONDS),"-n",str(REQUEST_LIMIT),css],stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_scene(scenes,"warn",capture,DURATION_LIMIT_SECONDS,bench)
                warn = json.loads((scenes/"capture.json").read_text())["scenes"]["warn"]["event"]["event_id"]
                state = get("cpu-state")
                active, = [e for e in state["events"] if e["event_id"]==warn and e["pod_uid"]==old["uid"] and not e["recovered_at"]]
                assert bench.poll() is None and inventory()[0]["uid"]==old["uid"]
                save(folder/"open-before-restart.json",active)
                record["event_id"] = warn
                record["restart_requested_at"] = now()
                subprocess.run(kube+["rollout","restart","deployment/frontend"],check=True,timeout=15)
                record["restart_acknowledged_at"] = now()
                with (folder/"pod-transitions.jsonl").open("x",buffering=1) as f:
                    deadline = time.monotonic()+180
                    while time.monotonic()<deadline:
                        pods = inventory()
                        event = next((e for e in get("cpu-state")["events"] if e["event_id"]==warn),None)
                        print(json.dumps(dict(at=now(),pods=pods,cpu_event=event)),file=f)
                        if len(pods)==1 and pods[0]["uid"]!=old["uid"] and pods[0]["ready"] and not pods[0]["deleting"]:
                            record.update(new=pods[0],replacement_confirmed_at=now())
                            break
                        time.sleep(1)
                    else:
                        raise TimeoutError("Replacement Pod readiness or old UID disappearance not observed")
            finally:
                stop_process(bench)
                record["load_ended_by_check_at"] = now()
                record["benchmark_exit_code"] = bench.returncode
                save(folder/"timeline.json",record)
        end_event = next(e for e in get("cpu-state")["events"] if e["event_id"]==record["event_id"])
        if end_event.get("closure_reason") == "cpu_recovered":
            raise RuntimeError("Original CPU recovered before confirmed replacement; retain this attempt")
        wait_scene(scenes,"recovered",capture,150)
        if capture.wait(timeout=12):
            raise RuntimeError("Browser capture failed")
    finally:
        stop_process(capture)
        if "restart_requested_at" in record:
            proc = subprocess.run(kube+["rollout","status","deployment/frontend","--timeout=180s"],capture_output=True,text=True,timeout=190)
            record["rollout"] = {"at":now(),"exit_code":proc.returncode,"output":(proc.stdout+proc.stderr).strip()}
            record["final_pods"] = inventory()
        save(folder/"timeline.json",record)
        final = get("cpu-state")
        save(folder/"final-cpu-state.json",final)
        event = next((e for e in final["events"] if e["event_id"]==record.get("event_id")), {})
        proof = event.get("closure_evidence")
        if proof:
            params = urlencode(dict(resourceVersion=proof["resource_version"],resourceVersionMatch="Exact"))
            response = subprocess.run(kube+["get","--raw","/api/v1/namespaces/boutique/pods?"+params],
                                      capture_output=True,text=True,timeout=15)
            if response.returncode == 0:
                saved_list=json.loads(response.stdout)
                save(folder/"inventory-at-closure.json",dict(resource_version=saved_list["metadata"]["resourceVersion"],
                     pods=[dict(uid=p["metadata"]["uid"],name=p["metadata"]["name"],app=p["metadata"].get("labels",{}).get("app"),
                                created_at=p["metadata"]["creationTimestamp"],phase=p["status"]["phase"],
                                deleting=p["metadata"].get("deletionTimestamp")) for p in saved_list["items"]]))
            else:
                save(folder/"inventory-read-error.json",{"stderr":response.stderr})
            monitoring = ["kubectl","--kubeconfig",args.kubeconfig,"--context",args.context,"-n","monitoring"]
            agent_pods = json.loads(subprocess.check_output(monitoring+["get","pods","-l","app=node-agent",
                            "--field-selector","spec.nodeName="+proof["observer_node_id"],"-o","json"],timeout=12))["items"]
            agent, = [p for p in agent_pods if not p["metadata"].get("deletionTimestamp")]
            logs = subprocess.check_output(monitoring+["logs",agent["metadata"]["name"],"-c","agent","--since=15m"],
                                           text=True,timeout=20)
            receipts=[json.loads(line) for line in logs.splitlines() if line.startswith("{")]
            save(folder/"agent-receipt.json",[r for r in receipts if all(r.get(k)==proof[k] for k in ("agent_id","boot_id","seq"))])
        save(folder/"final-incidents.json",get("incidents?kind=cpu"))
        end = datetime.fromisoformat(get("services/summary")["generated_at"])+timedelta(seconds=1)
        query = urlencode(dict(service_id="frontend", start=(datetime.fromisoformat(start)-timedelta(seconds=60)).isoformat(),end=end.isoformat()))
        save(folder/"cpu-history.json",get("cpu-history?"+query))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context",choices=("kind-boutique-cpu-lifecycle","e5-boutique"),default="kind-boutique-cpu-lifecycle")
    parser.add_argument("--kubeconfig",required=True)
    parser.add_argument("--out",required=True,type=Path)
    parser.add_argument("--collector-port",type=int,default=13894)
    with ExitStack() as cleanup:
        run(parser.parse_args(),cleanup)

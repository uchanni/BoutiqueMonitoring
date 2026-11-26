"""Exercise one pre-provisioned checkout lab worker, leaving all three Lima VMs running."""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from urllib.parse import urlencode

from e4_order import attempt
from observe_e5 import Observer
from run_e1 import ROOT, forward, now, stop_process

TARGET = "e5-worker-b"
MEMBERS = ("e5-server", "e5-worker-a", TARGET)


def list_instances(lima, env):
    lima_home = Path(env["LIMA_HOME"])
    raw = subprocess.check_output([lima,"list","--json",*MEMBERS],env=env,text=True,timeout=15)
    instances = {r["name"]:r for r in map(json.loads,raw.splitlines())}
    assert set(instances)==set(MEMBERS)
    for name, row in instances.items():
        assert Path(row["dir"]).resolve(strict=True)==lima_home/name
    return {name:{k:row.get(k) for k in ("name","status","dir","vmType","arch")} for name,row in instances.items()}

def identify_instances(lima, env, reader):
    inventory = list_instances(lima, env)
    assert all(r["status"]=="Running" for r in inventory.values())
    kube_nodes = {n["name"]:n for n in reader.nodes()}
    assert set(kube_nodes)==set(MEMBERS)
    for name in MEMBERS:
        command = [lima,"shell","--workdir","/",name,"--","cat","/etc/machine-id"]
        machine = subprocess.check_output(command,env=env,text=True,timeout=20).strip()
        assert machine and machine==kube_nodes[name]["machine_id"]
        inventory[name].update(machine_id=machine,node_uid=kube_nodes[name]["uid"],boot_id=kube_nodes[name]["boot_id"])
    assert len({r["machine_id"] for r in inventory.values()})==3
    return inventory


def execute(o):
    output = ROOT/"evidence/experiments"/o.run
    screens = ROOT/"evidence/dashboard"/o.run
    state = o.state.resolve(strict=True)
    lima_home = (state/"vms").resolve(strict=True)
    if lima_home == (Path.home()/".lima").resolve():
        raise ValueError("Use the dedicated E5 Lima home")
    kube = ["kubectl","--context",o.context,"--kubeconfig",str(o.kubeconfig.resolve(strict=True))]
    reader = Observer(kube)
    lima = str((state/"lima/bin/limactl").resolve(strict=True))
    env = dict(os.environ,LIMA_HOME=str(lima_home))

    initial = identify_instances(lima, env, reader)
    if o.check_only:
        print(json.dumps(initial,indent=2))
        return
    output.mkdir(parents=True,exist_ok=True)
    if (output/"timeline.jsonl").exists() or (screens/"normal.png").exists():
        raise ValueError("Choose a fresh run ID")

    def save(name, data):
        (output/name).write_text(json.dumps(data,indent=2)+"\n")

    def mark(action):
        stamp = now()
        with (output/"timeline.jsonl").open("a") as stream:
            print(json.dumps(dict(action=action,at=stamp)),file=stream)
        return stamp

    def order(stage):
        data = attempt(o.frontend_port)
        with (output/"order-attempts.jsonl").open("a") as stream:
            print(json.dumps(dict(stage=stage,response=data)),file=stream)
        save(stage+"-order.json",data)
        return data

    def frame(stage):
        data = reader.frame(with_storage=True)
        save(stage+"-cluster.json",data)
        return data

    def validate_baseline(before):
        assert not before["errors"], before["errors"]
        assert {n["node_id"] for n in before["node_state"]["nodes"] if n["status"]=="HEALTHY"}==set(MEMBERS)
        assert all(n["ready"]["status"]=="True" for n in before["nodes"])
        collectors = [p for p in before["monitoring_pods"] if p["service"]=="collector" and not p["deleted_at"]]
        collector, = collectors
        assert collector["ready"]=="True" and collector["node"]!=TARGET and collector["pvcs"]
        volumes = [v for v in before["storage"] if v["claim"] in collector["pvcs"] and v["phase"]=="Bound"]
        assert len(volumes)==len(collector["pvcs"])
        assert any(p["node"]==TARGET and p["ready"]=="True" and p["service"]=="paymentservice"
                   for p in before["boutique_pods"])
        assert not any(e["node_id"]==TARGET and not e["recovered_at"] for e in before["node_state"]["events"])

    def wait_screen(stage,limit,proc):
        deadline = time.monotonic()+limit
        while not (screens/(stage+".png")).exists():
            if proc.poll() is not None or time.monotonic()>=deadline:
                raise RuntimeError(f"{stage} screenshot unavailable")
            time.sleep(1)

    def observe(stop):
        with (output/"observations.jsonl").open("x") as stream:
            while not stop.is_set():
                begin = time.monotonic()
                print(json.dumps(reader.frame()),file=stream,flush=True)
                stop.wait(max(0,5-(time.monotonic()-begin)))

    def change_power(verb, expected, key):
        # Do not create an instance if a name disappeared between stop and start.
        before = list_instances(lima, env)
        assert before[TARGET]["dir"]==initial[TARGET]["dir"]
        with (output/("vm-"+verb+".log")).open("a") as log:
            cmd = [lima,verb,"--tty=false",TARGET]
            proc = subprocess.Popen(cmd,env=env,stdout=log,stderr=subprocess.STDOUT)
            deadline = time.monotonic()+(420 if verb=="start" else 130)
            reached = False
            try:
                while time.monotonic()<deadline:
                    vm = list_instances(lima, env)
                    if vm[TARGET]["status"]==expected and not reached:
                        mark(key)
                        save("vm-"+expected.lower()+".json",vm)
                        reached = True
                    if reached and proc.poll() is not None:
                        break
                    if proc.poll() not in (None,0):
                        raise RuntimeError(f"VM {verb} failed; see {log.name}")
                    time.sleep(1)
                if not reached or proc.poll()!=0:
                    raise TimeoutError(f"VM {verb} did not finish")
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)

    save("vm-initial.json",initial)
    with ExitStack() as stack:
        forward(kube,"boutique","frontend",o.frontend_port,80,stack)
        forward(kube,"monitoring","collector",o.collector_port,8000,stack)
        before = frame("preflight")
        validate_baseline(before)
        for _ in range(4):
            if order("normal")["ok"]:
                break
            time.sleep(5)
        else:
            raise RuntimeError("Order did not complete before baseline")
        start = mark("baseline-start")
        stop = threading.Event()
        watcher = threading.Thread(target=observe,args=(stop,),daemon=True)
        watcher.start()
        stack.callback(watcher.join,15)
        stack.callback(stop.set)
        log = stack.enter_context((output/"capture.log").open("w"))
        capture = subprocess.Popen(["node","src/dashboard/capture_e5.cjs","--url",f"http://127.0.0.1:{o.collector_port}",
                                    "--node",TARGET,"--run",o.run,"--stage","all","--timeout-s","600"],
                                   cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        stack.callback(stop_process,capture)
        time.sleep(30)
        wait_screen("normal",60,capture)
        before_stop = frame("normal")
        validate_baseline(before_stop)
        older = {n["node_id"]:n["last_heartbeat_at"] for n in before["node_state"]["nodes"]}
        assert all(n["last_heartbeat_at"] > older[n["node_id"]] for n in before_stop["node_state"]["nodes"])
        assert identify_instances(lima, env, reader)==initial
        mark("stop-request")
        try:
            change_power("stop","Stopped","T1")
            wait_screen("suspected",85,capture)
            frame("suspected")
            order("suspected")
            deadline = time.monotonic()+45
            while time.monotonic()<deadline:
                nodes = reader.nodes()
                if any(n["name"]==TARGET and n["ready"]["status"]!="True" for n in nodes):
                    break
                time.sleep(3)
            frame("before-restart")
        finally:
            mark("start-request")
            if list_instances(lima, env)[TARGET]["status"]!="Running":
                change_power("start","Running","T3")
            else:
                mark("already-running")
        wait_screen("recovered",300,capture)
        deadline = time.monotonic()+240
        while time.monotonic()<deadline:
            cluster = frame("recovered")
            payment = cluster.get("payment_state",{})
            if payment.get("status")=="UP" and order("recovered")["ok"]:
                break
            time.sleep(5)
        else:
            mark("order-window-expired")
        # Preserve independent heartbeat and payment evidence even if checkout stays unavailable.
        after = identify_instances(lima, env, reader)
        save("vm-final.json",after)
        end = mark("observation-end")
        by_node = {n:reader.api("node-history?"+urlencode(dict(node_id=n,start=start,end=end)))["heartbeats"] for n in MEMBERS}
        save("heartbeats.json",dict(start=start,end=end,by_node=by_node))
        save("collector-effects.json",reader.effects(start,end))
        if not (output/"recovered-order.json").exists() or not json.loads((output/"recovered-order.json").read_text())["ok"]:
            raise RuntimeError("Recovered order not confirmed; the observation window and evidence were saved")


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--state",type=Path,required=True,help="the new E5 Lima workspace with vms/ and lima/bin/limactl")
    parser.add_argument("--context",required=True)
    parser.add_argument("--kubeconfig",type=Path,required=True)
    parser.add_argument("--frontend-port",type=int,default=13891)
    parser.add_argument("--collector-port",type=int,default=13892)
    parser.add_argument("--check-only",action="store_true")
    args = parser.parse_args()
    if not __debug__ or not re.fullmatch(r"e5-live-\d{2}",args.run):
        parser.error("Use a fresh e5-live-NN ID and Python with assertions enabled")
    execute(args)

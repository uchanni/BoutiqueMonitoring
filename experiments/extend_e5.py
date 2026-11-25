"""Observe an already restarted worker and retest checkout, with no VM or workload mutation."""
import argparse
from contextlib import ExitStack
from datetime import timedelta
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

from e4_order import attempt
from observe_e5 import Observer
from run_e1 import ROOT, forward, now
from run_e5 import MEMBERS
from verify_e5 import instant


def extend(o):
    folder = ROOT/"evidence/experiments"/o.run
    def save(name, data):
        (folder/name).write_text(json.dumps(data,indent=2)+"\n")

    def mark(action):
        stamp = now()
        with (folder/"timeline.jsonl").open("a") as out:
            print(json.dumps(dict(at=stamp,action=action)),file=out)
        return stamp

    marks = {entry["action"]:entry["at"] for entry in
             map(json.loads,(folder/"timeline.jsonl").read_text().splitlines())}
    assert "T3" in marks and "extended-start" not in marks
    previous = json.loads((folder/"recovered-order.json").read_text())
    if previous["ok"]:
        raise ValueError("Recovery already confirmed in the first window")
    kube = ["kubectl","--kubeconfig",str(o.kubeconfig),"--context",o.context]
    reader = Observer(kube)
    initial = json.loads((folder/"vm-initial.json").read_text())
    assert {n["name"]:n["uid"] for n in reader.nodes()}=={name:r["node_uid"] for name,r in initial.items()}
    rec = json.loads((ROOT/"evidence/dashboard"/o.run/"recovered.json").read_text())
    assert rec["event"]["recovered_at"] and rec["target"]["status"]=="HEALTHY"
    deadline = instant(marks["T3"])+timedelta(minutes=20)

    def observe(finished):
        with (folder/"observations-extended.jsonl").open("x") as stream:
            while not finished.is_set():
                start = time.monotonic()
                frame = reader.frame()
                frame["boutique_pods"] = [p for p in frame.get("boutique_pods",[]) if p["service"] in
                                          ("checkoutservice","cartservice","paymentservice","frontend")]
                print(json.dumps(frame),file=stream,flush=True)
                finished.wait(max(0,10-(time.monotonic()-start)))

    with ExitStack() as stack:
        forward(kube,"boutique","frontend",o.frontend_port,80,stack)
        mark("extended-start")
        finished = threading.Event()
        observer = threading.Thread(target=observe,args=(finished,),daemon=True)
        observer.start()
        stack.callback(observer.join,15)
        stack.callback(finished.set)
        while instant(now())+timedelta(seconds=22) <= deadline:
            started = time.monotonic()
            outcome = attempt(o.frontend_port)
            with (folder/"order-attempts.jsonl").open("a") as log:
                print(json.dumps(dict(stage="extended",response=outcome)),file=log)
            save("extended-order.json",outcome)
            if outcome["ok"]:
                break
            time.sleep(min(max(0,45-(time.monotonic()-started)),max(0,(deadline-instant(now())).total_seconds())))
        save("extended-cluster.json",reader.frame(with_storage=True))
        check = subprocess.check_output([sys.executable,"-B",str(ROOT/"experiments/run_e5.py"),o.run,
                                         "--state",str(o.state),"--kubeconfig",str(o.kubeconfig),
                                         "--context",o.context,"--check-only"])
        save("vm-final.json",json.loads(check))
        end = mark("extended-end")
        start = marks["baseline-start"]
        params = lambda n: urlencode(dict(node_id=n,start=start,end=end))
        save("heartbeats-extended.json",dict(start=start,end=end,by_node={
            n:reader.api("node-history?"+params(n))["heartbeats"] for n in MEMBERS}))
        save("collector-effects-extended.json",reader.effects(start,end))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--kubeconfig",type=Path,required=True)
    parser.add_argument("--context",required=True)
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--frontend-port",type=int,default=13893)
    options=parser.parse_args()
    if not __debug__ or not re.fullmatch(r"e5-live-\d{2}",options.run):
        parser.error("Use an existing E5 run ID and Python assertions")
    extend(options)

"""Record one fixed 350ms checkout-to-payment latency trial in a local kind cluster."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timedelta
import ipaddress
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time
from urllib.parse import urlencode

from run_e1 import ROOT, forward, now, stop_process

TARGET = "checkoutservice"
CONTROL = "payment-probe"
PREFIX = "/api/v1/namespaces/monitoring/services/collector/proxy/api/v1/"


def setup(kube, docker, context):
    def read(*args):
        return json.loads(subprocess.check_output([*kube, *args], timeout=8))
    candidates = read("-n", "boutique", "get", "pod", "-l", "app=checkoutservice", "-o", "json")
    pod, = [p for p in candidates["items"] if not p["metadata"].get("deletionTimestamp") and
            p["status"]["phase"] == "Running" and all(s["ready"] for s in p["status"]["containerStatuses"])]
    meta = pod["metadata"]
    node = pod["spec"]["nodeName"]
    service = read("-n", "boutique", "get", "svc", "paymentservice", "-o", "json")
    assert service["spec"].get("selector", {}).get("app") == "paymentservice"
    address = str(ipaddress.IPv4Address(service["spec"]["clusterIP"]))
    assert any(p["port"] == 50051 and p["protocol"] == "TCP" for p in service["spec"]["ports"])
    assert not pod["spec"].get("hostNetwork") and "path-probe" in {s["name"] for s in pod["spec"]["containers"]}
    host = subprocess.check_output([*docker,"context","inspect","--format","{{.Endpoints.docker.Host}}"],text=True).strip()
    assert host.startswith("unix://"), "requires local Docker Engine"
    runtime = json.loads(subprocess.check_output([*docker, "inspect", node], timeout=8))[0]
    assert context == "kind-" + runtime["Config"]["Labels"]["io.x-k8s.kind.cluster"]
    cmd = [*docker, "exec", node]
    def node_read(*args):
        return subprocess.check_output([*cmd, *args], text=True, timeout=8)
    boxes = json.loads(node_read("crictl","pods","--namespace","boutique","--name",meta["name"],"-o","json"))
    box, = [b for b in boxes["items"] if b["metadata"]["uid"] == meta["uid"] and b["state"] == "SANDBOX_READY"]
    reported = json.loads(node_read("crictl","inspectp",box["id"]))
    assert reported["status"]["metadata"]["uid"] == meta["uid"]
    ns_path, = [r["path"] for r in reported["info"]["runtimeSpec"]["linux"]["namespaces"] if r["type"]=="network"]
    assert re.fullmatch(r"/var/run/netns/cni-[0-9a-f-]+",ns_path)
    inode = node_read("stat","-Lc","%i",ns_path).strip()
    inside = subprocess.check_output([*kube,"-n","boutique","exec",meta["name"],"-c","path-probe","--",
                                      "python","-c","import os;print(os.stat('/proc/self/ns/net').st_ino)"],text=True).strip()
    assert inode == inside
    ns = Path(ns_path).name
    def qdisc():
        return json.loads(node_read("tc","-n",ns,"-j","qdisc","show","dev","eth0"))
    def stats():
        listing = node_read("tc","-n",ns,"-s","qdisc","show","dev","eth0")
        parent = ["parent", "7e30:"] if "qdisc prio 7e30: root" in listing else ["root"]
        return dict(qdisc=listing, filters=node_read("tc","-n",ns,"-s","filter","show","dev","eth0",*parent))
    original = qdisc()
    assert len(original)==1 and original[0]["kind"]=="noqueue" and original[0]["root"] and not stats()["filters"].strip()
    config = node_read("sh","-c","zcat /proc/config.gz | grep -E 'CONFIG_NET_SCH_(PRIO|NETEM)=|CONFIG_NET_CLS_U32='")
    assert all(k+"=y" in config for k in ["CONFIG_NET_SCH_PRIO","CONFIG_NET_SCH_NETEM","CONFIG_NET_CLS_U32"])
    control_uid, = [p["metadata"]["uid"] for p in read("-n","monitoring","get","pods","-l","app=payment-probe","-o","json")["items"]
                    if not p["metadata"].get("deletionTimestamp") and p["status"]["phase"] == "Running"]
    info=dict(at=now(),context=context,node=node,pod=meta["name"],uid=meta["uid"],sandbox=box["id"],
              namespace=ns,inode=inode,payment_ip=address,service_uid=service["metadata"]["uid"],
              control_uid=control_uid,kernel=node_read("uname","-r").strip(),kernel_config=config,qdisc=original)
    return info, qdisc, stats, read


def collect_context(kube, folder, screens, incident_stage="warn"):
    """Read evidence spanning the screenshot windows and other live rule families."""
    timeline = {r["action"]: r["at"] for r in map(json.loads, (folder/"timeline.jsonl").read_text().splitlines())}
    def store(name, args):
        payload = json.loads(subprocess.check_output([*kube, *args], timeout=15))
        (folder/name).write_text(json.dumps(payload, indent=2)+"\n")
    states = [json.loads((screens/(stage+".json")).read_text())["path_state"]
              for stage in ("normal", incident_stage, "recovered") if (screens/(stage+".json")).exists()]
    if states:
        end = datetime.fromisoformat(max(s["window_end"] for s in states).replace("Z","+00:00"))
        query = urlencode({"start": min(s["window_start"] for s in states),
                           "end": (end + timedelta(microseconds=1)).isoformat()})
        store("ui-window-history.json", ["get","--raw", PREFIX+"path-history?"+query])
    query_db = """
import json, os, sqlite3, sys
from pathlib import Path
db = sqlite3.connect(Path(os.environ["E2_DB_PATH"]).resolve().as_uri()+"?mode=ro", uri=True)
db.row_factory = sqlite3.Row
tables = ("events", "heartbeat_events", "cpu_events", "path_events")
out = {"start":sys.argv[1], "end":sys.argv[2]}
for table in tables:
    rows = db.execute("SELECT event_id,rule_version,opened_at,recovered_at FROM "+table+
                      " WHERE opened_at>=? AND opened_at<=? ORDER BY opened_at", sys.argv[1:3])
    out[table] = [dict(r) for r in rows]
print(json.dumps(out))
"""
    store("events-in-window.json", ["-n","monitoring","exec","deploy/collector","--","python","-B","-c",query_db,
                                    timeline["baseline-start"],timeline["observation-end"]])


def main(opt, experiment="e3"):
    failure = experiment == "e4"
    phase = "failure" if failure else "delay"
    incident_stage = "failed" if failure else "warn"
    kube = ["kubectl","--context",opt.context]
    if opt.kubeconfig:
        kube += ["--kubeconfig",opt.kubeconfig]
    docker = ["docker","--context",opt.docker_context]
    info,qdisc,stats,kube_read = setup(kube,docker,opt.context)
    def api(route): return kube_read("get","--raw",PREFIX+route)
    out = ROOT/"evidence/experiments"/opt.run
    screen = ROOT/"evidence/dashboard"/opt.run
    if opt.check_only:
        print(json.dumps(info,indent=2))
        return
    out.mkdir(parents=True,exist_ok=True)
    if (out/"timeline.jsonl").exists() or (screen/"normal.json").exists():
        raise SystemExit("Choose a new execution ID")
    def save(name,data):
        (out/name).write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n")
    def record(file,**fields):
        with (out/file).open("a") as f:
            print(json.dumps(dict(at=now(),**fields),ensure_ascii=False),file=f)
    def event(action,**fields): record("timeline.jsonl",action=action,**fields)
    def order(phase):
        start=now()
        script = ROOT/("experiments/e4_order.py" if failure else "deploy/normal_order.py")
        proc=subprocess.run([sys.executable,"-B",str(script),"--port",str(opt.frontend_port)],
                            capture_output=True,text=True,timeout=45)
        if failure:
            result = json.loads(proc.stdout)
            save(phase+"-order.json",result)
            record("order-attempts.jsonl",phase=phase,response=result)
            return result["ok"]
        result=dict(start=start,end=now(),ok=proc.returncode==0)
        if proc.returncode: result["error"]=proc.stderr[-1200:]
        else: result["receipt"]=json.loads(proc.stdout)
        save(phase+"-order.json",result)
        return result["ok"]
    def state(phase):
        snapshot=api("path-state")
        record("path-states.jsonl",phase=phase,response=snapshot)
        return snapshot
    def inspect_phase(phase):
        save(phase+"-other-state.json",dict(at=now(),payment=api("payment-state"),nodes=api("resources/latest")["nodes"],
                                           cpu_events=api("cpu-state")["events"]))
    save("preflight.json",info)
    save("queue-before.json",stats())
    with ExitStack() as stack:
        forward(kube,"boutique","frontend",opt.frontend_port,80,stack)
        collector=forward(kube,"monitoring","collector",opt.collector_port,8000,stack)
        def poll(phase):
            nonlocal collector
            if collector.poll() is not None:
                collector=forward(kube,"monitoring","collector",opt.collector_port,8000,stack)
            return state(phase)
        for attempt in range(1,5):
            if order("normal"): break
            (out/"normal-order.json").rename(out/f"preflight-order-failed-{now().replace(':','-')}.json")
            if attempt==4: raise RuntimeError("normal order unavailable before injection")
            time.sleep(8)
        start=now()
        event("baseline-start")
        inspect_phase("normal")
        capture_log=stack.enter_context((out/"capture.log").open("w"))
        capture=subprocess.Popen(["node",str(ROOT/f"src/dashboard/capture_{experiment}.cjs"),"--url",
                                  f"http://127.0.0.1:{opt.collector_port}","--run",opt.run,"--stage","all",
                                  "--timeout-s","160"],cwd=ROOT,stdout=capture_log,stderr=subprocess.STDOUT)
        stack.callback(stop_process,capture)
        begin=time.monotonic()
        while True:
            baseline=poll("normal")
            if time.monotonic()-begin>=30 and (screen/"normal.png").exists(): break
            if time.monotonic()-begin>90 or capture.poll() is not None: raise RuntimeError("normal screen unavailable")
            time.sleep(2)
        routes={r["source_id"]:r for r in baseline["paths"]}
        assert all(routes[src]["status"]=="NORMAL" and routes[src]["latency_ms"]<=250 and routes[src]["source_pod_uid"]==uid
                   for src,uid in [(TARGET,info["uid"]),(CONTROL,info["control_uid"])])
        confirmed, _, _, _ = setup(kube, docker, opt.context)
        assert all(confirmed[k]==info[k] for k in ("uid","sandbox","inode","payment_ip","control_uid","qdisc"))
        cmd=[*docker,"exec","-i",info["node"],"sh","-c",(Path(__file__).with_name("e3_queue.sh")).read_text(),
             "boutique-path-trial",info["namespace"],info["payment_ip"],info["inode"],experiment,info["node"]]
        error=stack.enter_context((out/"queue-stderr.log").open("w"))
        actuator=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=error,text=True)
        applied=False
        try:
            if not select.select([actuator.stdout],[],[],10)[0] or actuator.stdout.readline().strip()!="READY":
                raise RuntimeError("could not install checkout qdisc")
            applied=True
            t1=now()
            event("T1",applied_at=t1)
            save("queue-active.json",stats())
            begin=time.monotonic()
            while time.monotonic()-begin<52:
                snapshot=poll(phase)
                target = next(r for r in snapshot["paths"] if r["source_id"]==TARGET)
                if (target["result"] in ("error","timeout") if failure else (target.get("latency_ms") or 0)>250): break
                time.sleep(2)
            order(phase)
            if failure:
                outcome=json.loads((out/"failure-order.json").read_text())
                if not any(r["path"]=="/cart/checkout" for r in outcome["requests"]) and time.monotonic()-begin < 45:
                    order(phase)
            while time.monotonic()-begin<100 and actuator.poll() is None:
                poll(phase)
                if (screen/(incident_stage+".json")).exists(): break
                time.sleep(2)
            inspect_phase(phase)
            save("queue-before-release.json",stats())
            if actuator.poll() is not None: raise RuntimeError("delay expired before observed release")
        finally:
            actuator.stdin.close()
            if actuator.wait(timeout=115)!=0 or qdisc()!=info["qdisc"]:
                raise RuntimeError("restore check failed")
            if applied:
                event("T3")
            save("queue-restored.json",stats())
        begin=time.monotonic()
        while time.monotonic()-begin<120:
            poll("restored")
            if (screen/"recovered.png").exists(): break
            time.sleep(2)
        restored = order("restored")
        if failure:
            for _ in range(3):
                if restored or time.monotonic()-begin >= 75: break
                time.sleep(3)
                restored = order("restored")
        inspect_phase("restored")
        end=now()
        event("observation-end")
        save("history.json",api("path-history?"+urlencode(dict(start=start,end=end))))
        save("final-state.json",api("path-state"))
        for source,ns,selector in ((TARGET,"boutique","app=checkoutservice"),(CONTROL,"monitoring","app=payment-probe")):
            logs=subprocess.check_output([*kube,"-n",ns,"logs","-l",selector,"-c","path-probe",
                                          "--since-time",start,"--tail=-1"],text=True,timeout=10)
            with (out/(source+"-agent.jsonl")).open("w") as output:
                for line in logs.splitlines():
                    if line.startswith("{"):
                        parsed=json.loads(line)
                        if parsed.get("sample",{}).get("source_id")==source:
                            print(json.dumps(parsed),file=output)
        collect_context(kube, out, screen, incident_stage)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--context",default=os.getenv("E3_CONTEXT"),required=not os.getenv("E3_CONTEXT"))
    parser.add_argument("--kubeconfig",default=os.getenv("KUBECONFIG"))
    parser.add_argument("--docker-context",default=os.getenv("DOCKER_CONTEXT","default"))
    parser.add_argument("--frontend-port",type=int,default=12891)
    parser.add_argument("--collector-port",type=int,default=12892)
    parser.add_argument("--check-only",action="store_true")
    opts=parser.parse_args()
    if not __debug__ or not re.fullmatch(r"e3-live-\d{2}",opts.run) or not opts.context.startswith("kind-"):
        parser.error("use e3-live-NN, a dedicated local kind context and unoptimized Python")
    main(opts)

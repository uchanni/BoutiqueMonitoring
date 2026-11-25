"""Read cluster evidence for an E5 VM run using the explicitly selected kubeconfig."""
import argparse
import concurrent.futures
import json
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from run_e1 import ROOT, now

API = "/api/v1/namespaces/monitoring/services/collector/proxy/api/v1/"


class Observer:
    def __init__(self, kube):
        self.kube = kube

    def read(self, *args):
        cmd = [*self.kube, "--request-timeout=8s", *args]
        return json.loads(subprocess.check_output(cmd, timeout=12, stderr=subprocess.PIPE))

    def api(self, path):
        return self.read("get", "--raw", API+path)

    def resources(self, kind, *args):
        return self.read(*args, "get", kind, "-o", "json")["items"]

    def nodes(self):
        result = []
        for row in self.resources("nodes"):
            meta, status = row["metadata"], row["status"]
            identity = status["nodeInfo"]
            result.append(dict(name=meta["name"], uid=meta["uid"], addresses=status["addresses"],
                               system_uuid=identity.get("systemUUID"), machine_id=identity.get("machineID"),
                               boot_id=identity.get("bootID"), ready=next(
                                   c for c in status["conditions"] if c["type"]=="Ready")))
        return result

    def pods(self, namespace):
        result = []
        for row in self.resources("pods", "-n", namespace):
            meta, spec, status = row["metadata"], row["spec"], row["status"]
            result.append(dict(namespace=namespace, name=meta["name"], uid=meta["uid"],
                               service=meta.get("labels",{}).get("app"), node=spec.get("nodeName"),
                               deleted_at=meta.get("deletionTimestamp"), phase=status["phase"],
                               ready=next((c["status"] for c in status.get("conditions",[]) if c["type"]=="Ready"), None),
                               containers=[dict(name=c["name"],ready=c["ready"],restarts=c["restartCount"],
                                                image_id=c.get("imageID")) for c in status.get("containerStatuses",[])],
                               pvcs=[v["persistentVolumeClaim"]["claimName"] for v in spec.get("volumes",[])
                                     if "persistentVolumeClaim" in v]))
        return result

    def endpoints(self):
        rows = self.read("-n","boutique","get","endpointslices","-l","kubernetes.io/service-name=paymentservice",
                         "-o","json")["items"]
        return [dict(pod=e.get("targetRef"),addresses=e["addresses"],conditions=e["conditions"],node=e.get("nodeName"))
                for row in rows for e in row["endpoints"]]

    def storage(self):
        pvcs = self.resources("pvc","-n","monitoring")
        names = {r["spec"].get("volumeName"):r["metadata"]["name"] for r in pvcs}
        return [dict(volume=r["metadata"]["name"],claim=names[r["metadata"]["name"]],
                     node_affinity=r["spec"].get("nodeAffinity"),phase=r["status"]["phase"],
                     storage_class=r["spec"].get("storageClassName")) for r in self.resources("pv")
                if r["metadata"]["name"] in names]

    def effects(self,start,end):
        query = """
import json,os,sqlite3,sys
from pathlib import Path
db = sqlite3.connect(Path(os.environ['E2_DB_PATH']).resolve().as_uri()+'?mode=ro',uri=True)
db.row_factory = sqlite3.Row
bounds = sys.argv[1:]
out = {}
for table in ('events','path_events','cpu_events','heartbeat_events'):
    statement = 'SELECT * FROM '+table+' WHERE opened_at>=? AND opened_at<? ORDER BY opened_at'
    out[table] = [dict(r) for r in db.execute(statement,bounds)]
out['payment_samples'] = [dict(r) for r in db.execute(
    'SELECT * FROM samples WHERE observed_at>=? AND observed_at<? ORDER BY observed_at,id',bounds)]
out['paths'] = [dict(r) for r in db.execute('SELECT * FROM tcp_paths ORDER BY path_id')]
print(json.dumps(out))
"""
        return self.read("-n","monitoring","exec","deploy/collector","--","python","-B","-c",query,start,end)

    def frame(self, with_storage=False):
        queries = {"node_state":lambda:self.api("node-state"),"payment_state":lambda:self.api("payment-state"),
                   "nodes":self.nodes, "boutique_pods":lambda:self.pods("boutique"),
                   "monitoring_pods":lambda:self.pods("monitoring"),"payment_endpoints":self.endpoints}
        if with_storage:
            queries["storage"] = self.storage
        frame = {"start":now(), "errors":{}}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(queries)) as pool:
            jobs = {name:pool.submit(query) for name,query in queries.items()}
            for name,job in jobs.items():
                try:
                    frame[name] = job.result()
                except (OSError,ValueError,subprocess.SubprocessError) as exc:
                    frame["errors"][name] = str(exc)
        frame["end"] = now()
        return frame


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run")
    parser.add_argument("--kubeconfig",type=Path,required=True)
    parser.add_argument("--context",required=True)
    commands = parser.add_subparsers(dest="command",required=True)
    snap = commands.add_parser("frame")
    snap.add_argument("phase",choices=["normal","suspected","recovered"])
    watch = commands.add_parser("watch")
    watch.add_argument("--seconds",type=int,default=480)
    history = commands.add_parser("history")
    history.add_argument("--node",action="append",required=True)
    history.add_argument("--start",required=True)
    history.add_argument("--end",required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"e5-live-\d{2}",args.run):
        parser.error("expected e5-live-NN")
    reader = Observer(["kubectl","--kubeconfig",str(args.kubeconfig),"--context",args.context])
    directory = ROOT/"evidence/experiments"/args.run
    directory.mkdir(parents=True,exist_ok=True)
    if args.command=="watch":
        end = time.monotonic()+args.seconds
        with (directory/"observations.jsonl").open("x") as out:
            while time.monotonic()<end:
                started = time.monotonic()
                print(json.dumps(reader.frame()),file=out,flush=True)
                time.sleep(max(0,5-(time.monotonic()-started)))
    elif args.command=="frame":
        with (directory/(args.phase+"-cluster.json")).open("x") as out:
            json.dump(reader.frame(with_storage=True),out,indent=2)
    else:
        rows = {}
        for name in args.node:
            params = urlencode(dict(node_id=name,start=args.start,end=args.end))
            rows[name] = reader.api("node-history?"+params)["heartbeats"]
        with (directory/"heartbeats.json").open("x") as out:
            json.dump(dict(start=args.start,end=args.end,by_node=rows),out,indent=2)


if __name__=="__main__":
    main()

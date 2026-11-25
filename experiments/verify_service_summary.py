"""Capture and independently replay two service-summary reads from a live Collector."""
import argparse
from collections import Counter
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
PROXY = "/api/v1/namespaces/monitoring/services/collector/proxy/api/v1/"
TARGETS = {"frontend","productcatalogservice","recommendationservice","cartservice","adservice",
           "currencyservice","checkoutservice","paymentservice","shippingservice","emailservice"}
FIELDS = ("agent_id","boot_id","seq","ready_endpoints","probe_result","latency_ms")


def read(path):
    return json.loads(path.read_text())


def instant(t):
    return datetime.fromisoformat(t.replace("Z","+00:00"))


def key(r):
    return (r["agent_id"],r["boot_id"],r["seq"])


def save(path, value):
    path.write_text(json.dumps(value,indent=2,ensure_ascii=False)+"\n")


def capture(folder, kube, context):
    if (folder/"summary-1.json").exists():
        raise ValueError("Use a new evidence directory")
    folder.mkdir(parents=True,exist_ok=True)

    def kubectl(*args):
        return subprocess.check_output([*kube,"--request-timeout=10s",*args],text=True,timeout=15)

    def api(route):
        return json.loads(kubectl("get","--raw",PROXY+route))

    svc = json.loads(kubectl("-n","boutique","get","services","-o","json"))
    ports = {r["metadata"]["name"]:r["spec"]["ports"][0]["port"] for r in svc["items"]
             if r["metadata"]["name"] in TARGETS}
    pods = []
    for label in ("payment-probe","collector"):
        group = json.loads(kubectl("-n","monitoring","get","pod","-l","app="+label,"-o","json"))
        pod, = [p for p in group["items"] if not p["metadata"].get("deletionTimestamp") and
                all(c["ready"] for c in p["status"]["containerStatuses"])]
        pods.append(dict(app=label,name=pod["metadata"]["name"],uid=pod["metadata"]["uid"],node=pod["spec"]["nodeName"],
                         containers=[dict(name=c["name"],image=c["image"],imageID=c["imageID"],restarts=c["restartCount"])
                                     for c in pod["status"]["containerStatuses"]]))
    save(folder/"deployment.json",dict(context=context,ports=ports,pods=pods))
    start = time.monotonic()
    while True:
        first = api("services/summary")
        if len(first["services"])==10 and all(r.get("sample") and
                (instant(first["generated_at"])-instant(r["sample"]["observed_at"])).total_seconds()<15
                for r in first["services"]):
            break
        if time.monotonic()-start >= 35:
            break
        time.sleep(2)
    save(folder/"summary-1.json",first)
    time.sleep(11)
    second = api("services/summary")
    save(folder/"summary-2.json",second)
    save(folder/"payment-state.json",api("payment-state"))
    save(folder/"node-state.json",api("node-state"))
    # Read the physical tables independently of the summary's union view. Only the
    # designated source, overlapping UTC windows, and statistical fields are needed.
    query = """
import json, os, sqlite3, sys
from pathlib import Path
uri = Path(os.environ['E2_DB_PATH']).resolve().as_uri()+'?mode=ro'
db = sqlite3.connect(uri,uri=True)
db.execute('PRAGMA query_only=ON')
db.row_factory=sqlite3.Row
rows=[]
for name,service in [('samples',"'paymentservice'"),('service_samples','service_id')]:
    sql = ('SELECT '+service+' AS service_id,id AS sample_id,observed_at,received_at,probe_result,latency_ms FROM '
           +name+" WHERE source_id='payment-probe' AND observed_at>? AND observed_at<=? ORDER BY observed_at,id")
    rows.extend(dict(r) for r in db.execute(sql,sys.argv[1:]))
print(json.dumps(rows))
"""
    until = max([second["window_end"]]+[r["sample"]["observed_at"] for r in second["services"] if r.get("sample")])
    raw = kubectl("-n","monitoring","exec",pods[1]["name"],"-c","collector","--","python","-B","-c",query,
                  first["window_start"],until)
    save(folder/"stats-inputs.json",json.loads(raw))
    since = min(instant(r["sample"]["observed_at"]) for r in first["services"] if r.get("sample"))-timedelta(seconds=2)
    records = kubectl("-n","monitoring","logs",pods[0]["name"],"-c","agent","--since-time",
                      since.isoformat().replace("+00:00","Z"))
    with (folder/"agent-deliveries.jsonl").open("w") as out:
        for line in records.splitlines():
            if line.startswith("{"):
                row = json.loads(line)
                if "sample" in row:
                    print(json.dumps(row),file=out)
    details = {}
    for summary in (first,second):
        for row in summary["services"]:
            if row["sample"] is None:
                continue
            name = row["service_id"]
            sample_id = row["sample"]["sample_id"]
            details[f"{name}/{sample_id}"] = api(detail_route(name,sample_id))
    save(folder/"sample-details.json",details)


def detail_route(name,sample_id):
    return f"services/{name}/samples/{sample_id}"


def audit(folder):
    first,second = [read(folder/("summary-"+n+".json")) for n in ("1","2")]
    deploy = read(folder/"deployment.json")
    assert set(deploy["ports"])==TARGETS
    probe, = [p for p in deploy["pods"] if p["app"]=="payment-probe"]
    logs = [json.loads(l) for l in (folder/"agent-deliveries.jsonl").read_text().splitlines() if l]
    deliveries = {}
    for entry in logs:
        if entry["delivered"]:
            k = key(entry["sample"])
            if k in deliveries:
                assert deliveries[k]==entry
            deliveries[k] = entry
    details = read(folder/"sample-details.json")
    raw = read(folder/"stats-inputs.json")
    comparisons = {}
    for i,snapshot in enumerate((first,second)):
        ts = instant(snapshot["generated_at"])
        start = instant(snapshot["window_start"])
        assert instant(snapshot["window_end"])==ts and (ts-start).total_seconds()==900
        assert len(snapshot["services"])==10 and {r["service_id"] for r in snapshot["services"]}==TARGETS
        counts = Counter(r["status"] for r in snapshot["services"])
        assert snapshot["counts"]=={s:counts[s] for s in ("UP","WARN","DOWN","UNKNOWN")}
        snapshot_keys = set()
        for r in snapshot["services"]:
            name = r["service_id"]
            assert r["reason"] and r["source_id"]=="payment-probe"
            assert (r["method"],r["port"])==("http" if name=="frontend" else "tcp",deploy["ports"][name])
            sample = r["sample"]
            k = key(sample)
            assert k not in snapshot_keys
            snapshot_keys.add(k)
            receipt = deliveries[k]
            assert receipt["service_id"]==name and receipt["sample"]["source_id"]=="payment-probe"
            assert receipt["sample"].get("service_id","paymentservice")==name
            assert all(receipt["sample"][f]==sample[f] for f in FIELDS)
            assert instant(receipt["sample"]["observed_at"])==instant(sample["observed_at"])==instant(r["last_observed_at"])
            assert instant(sample["received_at"])<=ts
            age = (ts-instant(sample["observed_at"])).total_seconds()
            assert -5 <= age < 15
            found = details[f"{name}/{sample['sample_id']}"]
            detail = found.get("sample",found)
            assert all(detail[f]==sample[f] for f in (*FIELDS,"received_at","observed_at","sample_id"))
            assert detail["service_id"]==name and detail["source_id"]=="payment-probe"
            inputs = [x for x in raw if x["service_id"]==name and start<instant(x["observed_at"])<=ts
                      and instant(x["received_at"])<=ts]
            # Agent and Collector clocks may differ slightly. Match source rows
            # independently of the statistics window's upper observation bound.
            source_rows = [x for x in raw if x["service_id"]==name and x["sample_id"]==sample["sample_id"]]
            original, = source_rows
            assert all(original[f]==sample[f] for f in ("received_at","observed_at","probe_result","latency_ms"))
            groups = Counter(x["probe_result"] for x in inputs)
            successes = sorted(x["latency_ms"] for x in inputs if x["probe_result"]=="success" and x["latency_ms"] is not None)
            attempts = len(inputs)-groups["unknown"]
            p95 = successes[(95*len(successes)+99)//100-1] if successes else None
            assert [r[k+"_count"] for k in ("success","error","timeout")] == [groups[k] for k in ("success","error","timeout")]
            assert (r["p95_ms"],r["attempt_count"]) == (p95,attempts)
            expected_rate = (groups["error"]+groups["timeout"])/attempts if attempts else None
            assert r["error_rate"] == expected_rate
            if i:
                before = comparisons[name]
                assert before["agent_id"]==k[0] and before["boot_id"]==k[1] and before["seq"]<k[2]
                assert instant(before["observed_at"])<instant(sample["observed_at"])
                advance = (instant(sample["observed_at"])-instant(before["observed_at"])).total_seconds()
                comparisons[name] = dict(first_seq=before["seq"],second_seq=k[2],elapsed_observed_seconds=advance,
                                         first_sample_id=before["sample_id"],second_sample_id=sample["sample_id"],
                                         status=r["status"],age_seconds=round(age,6),attempts=attempts,p95_ms=p95)
            else:
                comparisons[name] = sample
    current_pay = read(folder/"payment-state.json")
    old_events = read(ROOT/"evidence/experiments/e5-live-01/collector-effects.json")["events"]
    payment_events = {e["event_id"]:e for e in current_pay["events"]}
    for old in old_events:
        assert all(payment_events[old["event_id"]][k]==old[k] for k in ("opened_at","recovered_at","severity"))
    nodes = read(folder/"node-state.json")
    e5 = read(ROOT/"evidence/experiments/e5-live-01/independent-check.json")
    event, = [e for e in nodes["events"] if e["event_id"]==e5["event_id"]]
    assert (instant(event["opened_at"]),instant(event["recovered_at"]))==(instant(e5["t2"]),instant(e5["t4"]))
    assert event["affected_services"]==e5["affected"] and event["recovery_sample_ids"]==[r["sample_id"] for r in e5["recovery_heartbeats"]]
    return dict(first=first["generated_at"],second=second["generated_at"],counts=[s["counts"] for s in (first,second)],
                samples_matched=len(details),stats_windows_checked=20,probe_pod_uid=probe["uid"],per_service=comparisons,
                retained_node_event=event["event_id"],retained_payment_events=[e["event_id"] for e in old_events])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path)
    p.add_argument("--kubeconfig",type=Path)
    p.add_argument("--context")
    options=p.parse_args()
    if not __debug__ or bool(options.kubeconfig)!=bool(options.context):
        p.error("Use Python assertions and supply both --context and --kubeconfig for live collection")
    if options.kubeconfig:
        capture(options.directory,["kubectl","--context",options.context,"--kubeconfig",str(options.kubeconfig)],options.context)
    result=audit(options.directory)
    print(json.dumps(result,indent=2))

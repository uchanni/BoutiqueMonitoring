"""Recalculate E1 evidence from one run directory without accessing the cluster."""
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys


def ts(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def summarize(folder):
    def read(name):
        return json.loads((folder/name).read_text())
    def lines(name):
        return [json.loads(line) for line in (folder/name).read_text().splitlines()]

    ops = {r["action"]: r["at"] for r in lines("timeline.jsonl")}
    start, t1, t3 = map(ts,[ops["baseline-start"],ops["T1"],ops["T3"]])
    history = read("cpu-history.json")["samples"]
    ids = {r["sample_id"]: r for r in history}
    assert len(ids)==len(history)
    deployment = read("deployment.json")["containers"]
    native = {}
    for frame in lines("kubelet.jsonl"):
        for c in frame["containers"]:
            cpu = c["cpu"] or {}
            if cpu.get("time") and cpu.get("usageNanoCores") is not None:
                native[c["pod"]["uid"], c["container"],ts(c["start_time"]),ts(cpu["time"])]=cpu["usageNanoCores"]
    phases={}
    for d in deployment:
        uid=d["uid"]
        rows=[r for r in history if r["pod_uid"]==uid and r["container_name"]=="server"]
        limit=Decimal(d["limits"]["cpu"].removesuffix("m"))/1000
        assert rows and limit==Decimal(".2")
        matches=0
        phases[d["app"]]={}
        for name,a,b in [("normal",start,t1),("load",t1,t3),("after",t3,ts(ops["observation-end"]))]:
            distinct={}
            for r in rows:
                if not a<=ts(r["observed_at"])<b or r["cpu_observed_at"] is None or r["cpu_cores"] is None:
                    continue
                pct=100*Decimal(str(r["cpu_cores"]))/limit
                assert Decimal(str(r["utilization_pct"]))==pct
                at=ts(r["cpu_observed_at"])
                key=(uid,"server",ts(r["container_started_at"]),at)
                if key in native:
                    assert Decimal(str(r["cpu_cores"]))*10**9 == native[key]
                    matches+=1
                distinct[at]=float(pct)
            phases[d["app"]][name]=dict(distinct=len(distinct),low=min(distinct.values(),default=None),
                                        peak=max(distinct.values(),default=None))
        phases[d["app"]]["api_rows_matching_kubelet"]=matches
    initial=lines("states.jsonl")[0]["state"]["events"]
    old_ids={e["event_id"] for e in initial}
    observed = [(ts(f["at"]),next(c["status"] for c in f["state"]["containers"]
                                  if c["service_id"]=="frontend" and c["container_name"]=="server"))
                for f in lines("states.jsonl") if f["phase"]=="normal"]
    # Attribute each interval to the preceding observed status, clamped to the baseline.
    normal_seconds=sum((min(b,t1)-a).total_seconds() for (a,status), (b,_) in
                       zip(observed,observed[1:]+[(t1,None)]) if status=="NORMAL" and a<t1)
    events=[e for e in read("final-state.json")["events"] if e["event_id"] not in old_ids]
    all_matches=[]
    for e in events:
        check={}
        for field, length in [("opening_sample_ids",3),("recovery_sample_ids",2)]:
            samples=[ids[i] for i in e[field]]
            if not samples and field.startswith("recovery") and e["recovered_at"] is None:
                continue
            assert len(samples)==length
            assert len({r["cpu_observed_at"] for r in samples})==length
            voters=[r["sample_id"] for r in history if r["voted"] and
                    (r["pod_uid"],r["container_name"],r["container_started_at"])==
                    (e["pod_uid"],e["container_name"],e["container_started_at"])]
            first=voters.index(samples[0]["sample_id"])
            assert voters[first:first+length]==e[field]
            assert ts(samples[-1]["received_at"])==ts(e["opened_at"] if length==3 else e["recovered_at"])
            for r in samples:
                assert (r["pod_uid"],r["container_name"],r["container_started_at"])==(e["pod_uid"],e["container_name"],e["container_started_at"])
                assert r["voted"]==1 and (r["utilization_pct"]>=80 if length==3 else r["utilization_pct"]<70)
            check[field]=[{k:r[k] for k in ("sample_id","cpu_observed_at","cpu_cores","utilization_pct")} for r in samples]
        all_matches.append(dict(event=e,proof=check))
    screens={}
    for stage in ("normal","warn","recovered"):
        d=folder.parents[1]/"dashboard"/folder.name
        if (d/(stage+".json")).exists():
            m=json.loads((d/(stage+".json")).read_text())
            assert hashlib.sha256((d/(stage+".png")).read_bytes()).hexdigest()==m["sha256"]
            if m["event"]:
                assert any(m["event"]["event_id"]==x["event_id"] for x in events)
            screens[stage]=m["captured_at"]
    return dict(ops=ops,normal_observed_seconds=normal_seconds,normal_wall_seconds=(t1-start).total_seconds(),load_seconds=(t3-t1).total_seconds(),
                target_and_control=phases,events=all_matches,captures=screens)


if __name__=="__main__":
    print(json.dumps(summarize(Path(sys.argv[1]).resolve()),indent=2))

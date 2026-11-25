"""Recompute E4 verdicts from the saved API, probe, order, queue and screen records."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

from verify_e3 import CONTROL, TARGET, ROUTE, dt, key, lines, measurements, read, verify_window


RULE = "path-failure-v1"
FAIL = ("error", "timeout")


def verify(folder):
    screens = folder.parents[1]/"dashboard"/folder.name
    timeline = {row["action"]:dt(row.get("applied_at", row["at"])) for row in lines(folder/"timeline.jsonl")}
    start, t1, t3, end = [timeline[x] for x in ("baseline-start","T1","T3","observation-end")]
    assert 30 <= (t1-start).total_seconds() and 0 < (t3-t1).total_seconds() <= 120
    info = read(folder/"preflight.json")
    samples = [r for r in read(folder/"history.json")["samples"] if start <= dt(r["observed_at"]) < end]
    indexes = {r["sample_id"]:r for r in samples}
    assert len(samples) == len(indexes) == len({key(r) for r in samples})
    phases = {"normal":{}, "failure":{}, "restored":{}}
    for source, uid in ((TARGET,info["uid"]),(CONTROL,info["control_uid"])):
        source_rows = [r for r in samples if r["source_id"]==source]
        deliveries = [x["sample"] for x in lines(folder/(source+"-agent.jsonl")) if x["delivered"]
                      and start <= dt(x["sample"]["observed_at"]) < end]
        original = {key(r):r for r in deliveries}
        assert set(original) == {key(r) for r in source_rows}
        for r in source_rows:
            assert (r["destination_id"], r["port"], r["method"]) == ROUTE
            assert r["source_pod_uid"] == uid and dt(original[key(r)]["observed_at"]) == dt(r["observed_at"])
            assert all(r[k] == original[key(r)][k] for k in ("result","latency_ms","destination_id","method","port","source_pod_uid"))
        for phase, lo, hi in (("normal",start,t1),("failure",t1,t3),("restored",t3,end)):
            stats = measurements([r for r in source_rows if lo <= dt(r["observed_at"]) < hi])
            counts = Counter(stats["counts"])
            attempts = stats["n"]-counts["unknown"]
            stats.update(attempts=attempts, error_rate=(counts["error"]+counts["timeout"])/attempts if attempts else None)
            phases[phase][source] = stats

    final = read(folder/"final-state.json")
    events = [e for e in final["events"] if start <= dt(e["opened_at"]) <= end]
    baseline = lines(folder/"path-states.jsonl")[0]["response"]
    prior = {e["event_id"]:e for e in baseline["events"]}
    persisted = {e["event_id"]:e for e in final["events"] if e["event_id"] in prior}
    assert persisted == prior, "a pre-existing path event changed"
    db = read(folder/"events-in-window.json")
    assert {e["event_id"] for e in events} == {e["event_id"] for e in db["path_events"]}
    expected = [e for e in events if e["rule_version"]==RULE and e["source_id"]==TARGET
                and (e["destination_id"],e["port"],e["method"]) == ROUTE and t1 <= dt(e["opened_at"]) < t3]
    # Keep a usable missed/duplicate-event verdict even when no failure screen exists.
    packet_counts = {}
    for stage in ("queue-active","queue-before-release"):
        snap = read(folder/(stage+".json"))
        assert all(x in snap["filters"] for x in ("u32", "7e30:2", "7e30:3"))
        packet_counts[stage] = {handle:int(drops) for handle,drops in re.findall(
            r"qdisc netem (7e3[12]):[^\n]*loss 100%[^\n]*\n[^\n]*?dropped (\d+)", snap["qdisc"])}
    syn_drops = packet_counts["queue-before-release"]["7e31"]-packet_counts["queue-active"]["7e31"]
    failures = sum(phases["failure"][TARGET]["counts"].get(r,0) for r in FAIL)
    valid_injection = syn_drops>0 and failures>=3
    counts = dict(valid_injections=int(valid_injection),missed=int(valid_injection and not expected),
                  duplicate=max(0,len(expected)-1),
                  normal_false_positives=sum(dt(e["opened_at"])<t1 for e in events))
    if len(expected)!=1 or not expected[0]["recovered_at"]:
        return dict(pass_all=False, phases=phases, new_events=events, queue_drop_counters=packet_counts, **counts)
    event, = expected
    assert event["severity"]=="CRITICAL" and event["threshold_ms"]==250
    t2, t4 = dt(event["opened_at"]), dt(event["recovered_at"])
    assert t3 < t4 <= end and (t4-t3).total_seconds() <= 120
    proof = {}
    for field, count, lo, hi in (("opening_sample_ids",3,t1,t2),("recovery_sample_ids",2,t3,t4)):
        rows = [indexes[i] for i in event[field]]
        assert len(rows)==count and dt(rows[-1]["received_at"])==hi
        assert all(lo <= dt(r["observed_at"]) <= dt(r["received_at"]) <= hi and r["source_id"]==TARGET and r["voted"] for r in rows)
        assert len({(r["agent_id"],r["boot_id"],r["source_pod_uid"]) for r in rows})==1
        slots = [int(dt(r["observed_at"]).timestamp()//5) for r in rows]
        assert slots==list(range(slots[0],slots[0]+count))
        if field=="opening_sample_ids":
            assert all(r["result"] in FAIL and r["latency_ms"] is None for r in rows)
        else:
            assert all(r["result"]=="success" and r["latency_ms"]<=250 for r in rows)
        proof[field] = [{k:r[k] for k in ("sample_id","observed_at","received_at","result","latency_ms")} for r in rows]

    captured = {}
    history = read(folder/"ui-window-history.json")["samples"]
    for stage, status in (("normal","NORMAL"),("failed","FAILED"),("recovered","NORMAL")):
        snap = read(screens/(stage+".json"))
        assert snap["sha256"] == hashlib.sha256((screens/(stage+".png")).read_bytes()).hexdigest()
        assert snap["stage"]==stage and snap["run_id"]==folder.name and snap["source"]=="live"
        assert snap["target"]["status"]==status and snap["control"]["status"]=="NORMAL" and snap["payment_state"]["status"]=="UP"
        if stage=="failed":
            assert snap["target"]["open_event_ids"].get(RULE)==event["event_id"]
            assert snap["event"]["event_id"]==event["event_id"] and snap["event"]["recovered_at"] is None
        else:
            assert RULE not in snap["target"]["open_event_ids"]
            if stage=="recovered":
                assert snap["event"]["event_id"]==event["event_id"] and snap["event"]["recovered_at"]==event["recovered_at"]
        window = verify_window(snap,history)
        for k in ("target","control"):
            path = snap[k]
            rate = (path["timeout_count"]+path["error_count"])/path["attempt_count"]
            assert path["error_rate"]==rate
            window[k].update(timeout=path["timeout_count"],error=path["error_count"],error_rate=rate)
        captured[stage] = {"at":snap["captured_at"],"p95_window":window}

    before, after = (read(folder/(stage+".json")) for stage in ("queue-before","queue-restored"))
    assert before["filters"]==after["filters"]=="" and before["qdisc"].splitlines()[0]==after["qdisc"].splitlines()[0]
    assert "qdisc noqueue 0: root" in after["qdisc"]

    orders = {}
    for stage in ("normal","failure","restored"):
        order = read(folder/(stage+"-order.json"))
        checkout = [r for r in order["requests"] if r["path"]=="/cart/checkout"]
        if checkout:
            request, = checkout
            begin = dt(request["start"])
            finish = dt(order["end"])
            orders[stage] = dict(result=request["result"], http_status=request.get("http_status"),
                                 start=request["start"], end=order["end"], seconds=(finish-begin).total_seconds(),
                                 order_id=order.get("receipt",{}).get("order_id"))
            if stage=="failure":
                assert t1 <= begin <= finish <= t3
            elif stage=="normal":
                assert finish <= start
            else:
                assert t4 <= begin <= finish <= end
        else:
            orders[stage] = {"result":"precheckout_failure", "requests":order["requests"]}

    correct_orders = (orders["normal"].get("order_id") and orders["restored"].get("order_id")
                      and orders["normal"]["order_id"]!=orders["restored"]["order_id"]
                      and orders["failure"]["result"] in ("http_error","client_timeout"))
    control_ok = all(p[CONTROL]["n"] and p[CONTROL]["counts"] == {"success":p[CONTROL]["n"]} for p in phases.values())
    other = [e for e in events if e!=event]
    return dict(pass_all=bool(correct_orders and control_ok and valid_injection and not other),
                t1=t1.isoformat(),t2=t2.isoformat(),t3=t3.isoformat(),t4=t4.isoformat(),
                baseline_seconds=(t1-start).total_seconds(),fault_seconds=(t3-t1).total_seconds(),
                detection_seconds=(t2-t1).total_seconds(),recovery_seconds=(t4-t3).total_seconds(),
                phases=phases,event=event,proof=proof,previous_path_events=list(prior),screens=captured,
                orders=orders,queue_drop_counters=packet_counts,**counts,
                other_path_events=other,other_rule_events={k:db[k] for k in ("events","cpu_events","heartbeat_events")})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    if not __debug__:
        parser.error("Python assertions must be enabled")
    result=verify(parser.parse_args().directory.resolve())
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["pass_all"] else 1)

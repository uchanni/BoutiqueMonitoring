"""Verify one archived E3 trial against its acceptance criteria without a cluster."""
import hashlib
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path


TARGET = "checkoutservice"
CONTROL = "payment-probe"
ROUTE = ("paymentservice", 50051, "tcp_connect")


def dt(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def read(path):
    return json.loads(path.read_text())


def lines(path):
    return [json.loads(s) for s in path.read_text().splitlines()]


def measurements(rows):
    counts = Counter(r["result"] for r in rows)
    good = sorted(r["latency_ms"] for r in rows if r["result"] == "success")
    return dict(counts=dict(counts), n=len(rows), min_ms=min(good, default=None),
                max_ms=max(good, default=None), p95_ms=good[math.ceil(.95*len(good))-1] if good else None)


def key(row):
    return row["agent_id"], row["boot_id"], row["seq"]


def verify_window(snapshot, history):
    window = snapshot["path_state"]
    lo, hi = dt(window["window_start"]), dt(window["window_end"])
    assert (hi-lo).total_seconds() == 900
    verified = {}
    for label in ("target", "control"):
        path = snapshot[label]
        rows = [r for r in history if r["source_id"] == path["source_id"]
                and lo < dt(r["observed_at"]) <= hi and dt(r["received_at"]) <= hi]
        stats = measurements(rows)
        counts = stats["counts"]
        assert stats["p95_ms"] == path["p95_ms"]
        assert len(rows)-counts.get("unknown", 0) == path["attempt_count"]
        for name in ("error", "timeout", "success"):
            assert counts.get(name, 0) == path[name+"_count"]
        verified[label] = {"p95_ms": stats["p95_ms"], "attempts": path["attempt_count"]}
    return verified


def audit(folder):
    timeline = {x["action"]: x for x in lines(folder/"timeline.jsonl")}
    start = dt(timeline["baseline-start"]["at"])
    t1 = dt(timeline["T1"]["applied_at"])
    t3 = dt(timeline["T3"]["at"])
    end = dt(timeline["observation-end"]["at"])
    assert (t1-start).total_seconds() >= 30 and 0 < (t3-t1).total_seconds() <= 120

    info = read(folder/"preflight.json")
    history = read(folder/"history.json")["samples"]
    index = {r["sample_id"]: r for r in history}
    assert len(index) == len(history) == len({key(r) for r in history})
    phases = {}
    for phase, lo, hi in (("normal", start, t1), ("delay", t1, t3), ("restored", t3, end)):
        phases[phase] = {}
        for source, uid in ((TARGET, info["uid"]), (CONTROL, info["control_uid"])):
            rows = [r for r in history if r["source_id"] == source and lo <= dt(r["observed_at"]) < hi]
            assert rows and all((r["destination_id"], r["port"], r["method"]) == ROUTE
                                and r["source_pod_uid"] == uid for r in rows)
            phases[phase][source] = measurements(rows)

    for source in (TARGET, CONTROL):
        deliveries = [x["sample"] for x in lines(folder/(source+"-agent.jsonl"))
                      if x["delivered"] and start <= dt(x["sample"]["observed_at"]) < end]
        receipts = {key(x): x for x in deliveries}
        rows = [r for r in history if r["source_id"] == source and start <= dt(r["observed_at"]) < end]
        assert {key(r) for r in rows} == receipts.keys()
        for r in rows:
            original = receipts[key(r)]
            assert dt(original["observed_at"]) == dt(r["observed_at"])
            assert all(original[k] == r[k] for k in ("result","latency_ms","source_pod_uid","method","port","destination_id"))

    all_events = read(folder/"events-in-window.json")
    events = [e for e in read(folder/"final-state.json")["events"] if start <= dt(e["opened_at"]) <= end]
    assert {e["event_id"] for e in events} == {e["event_id"] for e in all_events["path_events"]}
    matched = [e for e in events if e["source_id"] == TARGET and t1 <= dt(e["opened_at"]) < t3]
    assert len(matched) == 1, "expected one checkout latency incident within the delay window"
    event, = matched
    t2, t4 = dt(event["opened_at"]), dt(event["recovered_at"])
    assert event["severity"] == "WARNING" and event["rule_version"] == "path-latency-v1"
    assert t3 < t4 <= end and (t4-t3).total_seconds() <= 120
    assert (event["destination_id"], event["port"], event["method"]) == ROUTE
    proof = {}
    for field, n, low, high in (("opening_sample_ids", 3, t1, t2), ("recovery_sample_ids", 2, t3, t4)):
        rows = [index[i] for i in event[field]]
        assert len(rows) == n and dt(rows[-1]["received_at"]) == high
        assert all(r["source_id"] == TARGET and r["result"] == "success" and r["voted"] for r in rows)
        assert all(low <= dt(r["observed_at"]) <= dt(r["received_at"]) <= high for r in rows)
        slots = [int(dt(r["observed_at"]).timestamp()//5) for r in rows]
        assert slots == list(range(slots[0], slots[0]+n))
        assert all(r["latency_ms"] > 250 if n == 3 else r["latency_ms"] <= 250 for r in rows)
        proof[field] = [{k:r[k] for k in ("sample_id","latency_ms","observed_at","received_at")} for r in rows]

    orders = {}
    for stage in ("normal", "delay", "restored"):
        order = read(folder/(stage+"-order.json"))
        rec = order["receipt"]
        begin, completed = dt(rec["checkout_started_at"]), dt(rec["completed_at"])
        assert order["ok"] and rec["order_id"] and rec["http_status"]["/cart/checkout"] == 200
        assert begin <= completed
        if stage == "normal":
            assert completed <= start
        elif stage == "delay":
            assert t1 <= begin and completed <= t3
        else:
            assert t4 <= begin and completed <= end
        orders[stage] = dict(order_id=rec["order_id"], completed_at=rec["completed_at"],
                             checkout_seconds=(completed-begin).total_seconds())
    assert len({o["order_id"] for o in orders.values()}) == 3

    screen = folder.parents[1]/"dashboard"/folder.name
    window_history = read(folder/"ui-window-history.json")["samples"]
    captures = {}
    for stage, status in (("normal","NORMAL"), ("warn","WARN"), ("recovered","NORMAL")):
        snap = read(screen/(stage+".json"))
        assert hashlib.sha256((screen/(stage+".png")).read_bytes()).hexdigest() == snap["sha256"]
        assert snap["source"] == "live" and snap["run_id"] == folder.name and snap["stage"] == stage
        assert snap["target"]["status"] == status and snap["control"]["status"] == "NORMAL"
        if stage == "normal":
            assert snap["event"] is None
        else:
            assert snap["event"]["event_id"] == event["event_id"]
            assert snap["event"]["recovered_at"] == (event["recovered_at"] if stage == "recovered" else None)
        captures[stage] = dict(at=snap["captured_at"], p95_window=verify_window(snap, window_history))

    counters = {}
    for stage in ("queue-active", "queue-before-release"):
        qdisc = read(folder/(stage+".json"))["qdisc"]
        counters[stage] = {qid:int(packets) for qid,packets in
                           re.findall(r"qdisc netem (7e3[12]):[^\n]*\n\s*Sent \d+ bytes (\d+) pkt", qdisc)}
    assert counters["queue-before-release"]["7e31"] > counters["queue-active"]["7e31"]
    before, after = (read(folder/p) for p in ("queue-before.json", "queue-restored.json"))
    assert before["filters"] == after["filters"] == "" and before["qdisc"].splitlines()[0] == after["qdisc"].splitlines()[0]
    assert "qdisc noqueue 0: root" in after["qdisc"]
    normal_events = [e for e in events if start <= dt(e["opened_at"]) < t1]
    control_events = [e for e in events if e["source_id"] == CONTROL]
    return dict(t1=t1.isoformat(), t2=t2.isoformat(), t3=t3.isoformat(), t4=t4.isoformat(),
                baseline_seconds=(t1-start).total_seconds(), delay_seconds=(t3-t1).total_seconds(),
                detection_seconds=(t2-t1).total_seconds(), recovery_seconds=(t4-t3).total_seconds(),
                phases=phases, events=[dict(event=event, proof=proof)], orders=orders, screens=captures,
                delayed_queue_packets=counters, other_path_events=[e for e in events if e != event],
                normal_path_false_positives=len(normal_events), control_new_events=len(control_events),
                duplicate_target_events=len(matched)-1, missed_target_events=0, valid_injections=1,
                payment_cpu_heartbeat_new={k:len(all_events[k]) for k in ("events","cpu_events","heartbeat_events")})


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled")
    print(json.dumps(audit(Path(sys.argv[1]).resolve()), indent=2))

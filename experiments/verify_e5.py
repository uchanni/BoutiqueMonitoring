"""Recompute an actual multi-VM E5 trial from its recorded frames and heartbeat API rows."""
import argparse
from datetime import datetime
from collections import Counter
import hashlib
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def instant(value):
    return datetime.fromisoformat(value.replace("Z","+00:00"))


def seconds(later, earlier):
    return (instant(later)-instant(earlier)).total_seconds()


def rows_by_node(frame):
    return {n["node_id"]:n for n in frame["node_state"]["nodes"]}


def payment_pods(frame):
    return [{"uid":p["uid"],"node":p["node"],"ready":p["ready"],"name":p["name"]}
            for p in frame["boutique_pods"] if p["service"]=="paymentservice" and not p["deleted_at"]]


def verify(folder, first_only=False):
    screen = folder.parents[1]/"dashboard"/folder.name
    normal, outage, recovered = [read(folder/(s+"-cluster.json")) for s in ("normal","suspected","recovered")]
    marks = {r["action"]:r["at"] for r in (json.loads(l) for l in (folder/"timeline.jsonl").read_text().splitlines())}
    extended = not first_only and "extended-end" in marks
    if extended:
        recovered = read(folder/"extended-cluster.json")
    target = read(screen/"normal.json")["target"]["node_id"]
    baseline = rows_by_node(normal)
    controls = set(baseline)-{target}
    assert len(controls)==2 and all(n["status"]=="HEALTHY" for n in baseline.values())
    expected_nodes = {n["name"]:n for n in normal["nodes"]}
    assert set(expected_nodes)==set(baseline) and len({n["machine_id"] for n in expected_nodes.values()})==3
    assert all(n["ready"]["status"]=="True" for n in expected_nodes.values())
    vm_before, vm_stopped, vm_running, vm_final = [
        read(folder/("vm-"+stage+".json")) for stage in ("initial","stopped","running","final")]
    for snapshot in (vm_before,vm_stopped,vm_running,vm_final):
        assert set(snapshot)==set(baseline)
        assert all(snapshot[node]["status"]=="Running" for node in controls)
        assert all(snapshot[node]["dir"]==vm_before[node]["dir"] for node in snapshot)
    assert vm_stopped[target]["status"]=="Stopped" and vm_running[target]["status"]=="Running"
    for node in expected_nodes:
        assert vm_before[node]["machine_id"]==vm_final[node]["machine_id"]==expected_nodes[node]["machine_id"]
        assert vm_before[node]["node_uid"]==vm_final[node]["node_uid"]==expected_nodes[node]["uid"]
    before_pods = {p["uid"]:p for p in normal["boutique_pods"] if p["node"]==target and not p["deleted_at"]}
    preflight = read(folder/"preflight-cluster.json")
    prior = {e["event_id"] for e in preflight["node_state"]["events"]}
    new = [e for e in recovered["node_state"]["events"] if e["event_id"] not in prior
           and instant(e["opened_at"])>=instant(marks["baseline-start"])]
    matches = [e for e in new if e["node_id"]==target and e["rule_version"]=="heartbeat-v1"]
    counts = dict(valid_worker_stops=1,missed=int(not matches),duplicates=max(0,len(matches)-1))
    if len(matches)!=1 or not matches[0]["recovered_at"]:
        return dict(pass_all=False,new_events=new,**counts)
    event, = matches
    opened = next(e for e in outage["node_state"]["events"] if e["event_id"]==event["event_id"])
    assert opened["recovered_at"] is None and event["severity"]=="WARNING" and event["recovered_at"]
    assert rows_by_node(outage)[target]["status"]=="SUSPECTED" and rows_by_node(recovered)[target]["status"]=="HEALTHY"
    assert opened["affected_services"]==event["affected_services"] and opened["placement_known"]
    affected = {p["pod_uid"]:p for p in opened["affected_services"]}
    assert affected and all((p["namespace"],p["service_id"],p["pod_name"])==
                            ("boutique",before_pods[uid]["service"],before_pods[uid]["name"]) for uid,p in affected.items())
    # Check all mapped application Pods, including cases with multiple replicas on the target.
    apps = {"frontend","cartservice","productcatalogservice","currencyservice","paymentservice",
            "shippingservice","emailservice","checkoutservice","recommendationservice","adservice"}
    assert set(affected)=={uid for uid,p in before_pods.items() if p["service"] in apps}

    rows = read(folder/("heartbeats-extended.json" if extended else "heartbeats.json"))["by_node"]
    baseline_counts = {node:sum(r["accepted"] is True and instant(marks["baseline-start"])<=instant(r["received_at"])
                                    <instant(marks["stop-request"]) for r in rows[node]) for node in sorted(baseline)}
    target_rows = rows[target]
    lookup = {r["sample_id"]:r for r in target_rows}
    assert len(lookup)==len(target_rows)==len({(r["agent_id"],r["boot_id"],r["seq"]) for r in target_rows})
    opening, = [lookup[i] for i in event["opening_sample_ids"]]
    first, second = [lookup[i] for i in event["recovery_sample_ids"]]
    assert all(r["accepted"] is True and r["node_id"]==target for r in (opening,first,second))
    assert opening["received_at"]==event["last_heartbeat_at"] and seconds(event["opened_at"],opening["received_at"])>=20
    assert (first["agent_id"],first["boot_id"])==(second["agent_id"],second["boot_id"]) and first["seq"]<second["seq"]
    assert second["received_at"]==event["recovered_at"] and instant(first["received_at"])>instant(event["opened_at"])
    assert 0 < seconds(second["received_at"],first["received_at"]) < 20
    for node in controls:
        assert rows_by_node(outage)[node]["status"]=="HEALTHY"
        assert instant(rows_by_node(outage)[node]["last_heartbeat_at"])>instant(baseline[node]["last_heartbeat_at"])
    control_during = {node:sum(r["accepted"] is True and instant(marks["T1"])<=instant(r["received_at"])<instant(marks["start-request"])
                               for r in rows[node]) for node in sorted(controls)}
    assert all(control_during.values())

    hashes = {}
    for stage in ("normal","suspected","recovered"):
        shot = read(screen/(stage+".json"))
        hashes[stage] = hashlib.sha256((screen/(stage+".png")).read_bytes()).hexdigest()
        assert hashes[stage]==shot["sha256"] and shot["run_id"]==folder.name and shot["source"]=="live"
        if stage!="normal":
            assert shot["event"]["event_id"]==event["event_id"]
    collector_ids = []
    for frame in (normal,outage,recovered):
        collector, = [p for p in frame["monitoring_pods"] if p["service"]=="collector" and not p["deleted_at"]]
        assert collector["ready"]=="True" and collector["node"] in controls and collector["pvcs"]
        collector_ids.append(collector["uid"])
    volumes = [v for v in normal["storage"] if v["claim"] in collector["pvcs"]]
    assert volumes and all(v["phase"]=="Bound" for v in volumes)
    for volume in volumes:
        if volume["storage_class"]=="local-path":
            terms = volume["node_affinity"]["required"]["nodeSelectorTerms"]
            assert terms and all(any(expr["key"]=="kubernetes.io/hostname" and expr["operator"]=="In"
                                     and set(expr["values"]).issubset(controls) for expr in term["matchExpressions"])
                                 for term in terms)
    assert len(set(collector_ids))==1
    after = next(n for n in recovered["nodes"] if n["name"]==target)
    assert after["uid"]==expected_nodes[target]["uid"] and after["machine_id"]==expected_nodes[target]["machine_id"]
    orders = {stage:read(folder/(stage+"-order.json")) for stage in ("normal","suspected","recovered")
              if (folder/(stage+"-order.json")).exists()}
    if extended and (folder/"extended-order.json").exists():
        orders["extended"] = read(folder/"extended-order.json")
    assert orders["normal"]["ok"]
    recovered_order = orders.get("extended",orders.get("recovered",{}))
    if recovered_order.get("ok"):
        assert orders["normal"]["receipt"]["order_id"]!=recovered_order["receipt"]["order_id"]
    assert instant(orders["normal"]["end"])<=instant(marks["baseline-start"])
    assert instant(marks["T1"])<=instant(orders["suspected"]["start"])<=instant(orders["suspected"]["end"])<=instant(marks["start-request"])
    if recovered_order:
        assert instant(event["recovered_at"])<=instant(recovered_order["start"])
    frames = [json.loads(line) for line in (folder/"observations.jsonl").read_text().splitlines()]
    gap = None
    if extended:
        more = [json.loads(line) for line in (folder/"observations-extended.jsonl").read_text().splitlines()]
        gap = seconds(more[0]["start"],frames[-1]["end"])
        frames.extend(more)
    during = [r for r in frames if instant(marks["T1"])<=instant(r["start"]) and instant(r["end"])<=instant(marks["start-request"])]
    assert during and any("node_state" in r for r in during)
    changes = []
    last = None
    for rec in frames:
        node = next((n for n in rec.get("nodes",[]) if n["name"]==target),{})
        pay = rec.get("payment_state",{}).get("status")
        endpoints = [(e["node"],e["conditions"].get("ready")) for e in rec.get("payment_endpoints",[])]
        summary = (node.get("ready",{}).get("status"),pay,endpoints)
        if summary!=last:
            changes.append(dict(at=rec["end"],target_ready=summary[0],payment=pay,payment_endpoints=endpoints))
            last=summary
    t2, t4 = event["opened_at"],event["recovered_at"]
    effects = read(folder/("collector-effects-extended.json" if extended else "collector-effects.json"))
    node_events = {e["event_id"] for e in effects["heartbeat_events"]}
    assert node_events=={e["event_id"] for e in new}
    probe = next((r for r in effects["payment_samples"] if r["voted"] and r["probe_result"]=="success"
                  and r["ready_endpoints"] and instant(r["received_at"])>=instant(marks["T3"])),None)
    assert probe is not None
    successful_receipt = recovered_order.get("receipt") if recovered_order.get("ok") else None
    attempts = [json.loads(line) for line in (folder/"order-attempts.jsonl").read_text().splitlines()]
    order_totals = {}
    for stage in orders:
        all_requests = [x["response"]["requests"][-1] for x in attempts if x["stage"]==stage]
        order_totals[stage] = dict(Counter(r["path"]+" "+r["result"] for r in all_requests))
    return dict(pass_all=bool(recovered_order.get("ok") and len(new)==1),node_recovery_verified=True,**counts,
                order_attempt_counts=order_totals,host_observation_gap_seconds=gap,
                order_success_first_window=bool(orders.get("recovered",{}).get("ok")),
                order_success_extended=bool(orders.get("extended",{}).get("ok")),
                event_id=event["event_id"],target=target,affected=event["affected_services"],
                last_heartbeat=opening, recovery_heartbeats=[first,second],t1=marks["T1"],t2=t2,t3=marks["T3"],t4=t4,
                detection_seconds=seconds(t2,marks["T1"]),seconds_from_last_heartbeat=seconds(t2,opening["received_at"]),
                recovery_seconds=seconds(t4,marks["T3"]),baseline_seconds=seconds(marks["stop-request"],marks["baseline-start"]),
                control_heartbeats_during_stop=control_during,collector_uid=collector_ids[0],
                baseline_heartbeats=baseline_counts,
                other_node_events=[e for e in new if e!=event],normal_false_positives=sum(
                    instant(e["opened_at"])<instant(marks["stop-request"]) for e in new),
                collector_http_during_stop=dict(frames=len(during),node_state_success=sum("node_state" in r for r in during)),
                monitoring_volumes=volumes,readiness_observations=changes,
                first_payment_probe_success_after_restart=probe,
                restored_order=successful_receipt,
                order_seconds_after_vm_running=(seconds(successful_receipt["completed_at"],marks["T3"])
                                                if successful_receipt else None),
                order_seconds_after_node_recovery=(seconds(successful_receipt["completed_at"],t4)
                                                   if successful_receipt else None),
                payment_pods={s:payment_pods(f) for s,f in zip(("normal","suspected","recovered"),(normal,outage,recovered))},
                order_observations={s:{"ok":r["ok"],"start":r["start"],"end":r["end"],
                                       "requests":r["requests"]} for s,r in orders.items()},screens=hashes)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--first-window",action="store_true",help="evaluate only the initial order observation window")
    if not __debug__:
        parser.error("Use Python with assertions enabled")
    args = parser.parse_args()
    result = verify(args.directory.resolve(),first_only=args.first_window)
    print(json.dumps(result,indent=2))
    raise SystemExit(0 if result["pass_all"] else 1)

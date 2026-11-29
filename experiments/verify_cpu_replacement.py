"""Recheck the live CPU event, Pod identity change, replacement evidence and browser frames."""
import argparse
import json
from pathlib import Path

from verify_cpu_overview import timestamp, verify_png, verify_proof


def verify(folder):
    def read(name):
        return json.loads((folder/name).read_text())
    timeline = read("timeline.json")
    capture = read("screen/capture.json")
    incident_id = timeline["event_id"]
    old, new = timeline["old"], timeline["new"]
    assert timeline["context"] in ("kind-boutique-cpu-lifecycle","e5-boutique") and old["uid"] != new["uid"]
    assert timeline["rollout"]["exit_code"] == 0 and timeline["final_pods"] == [new] and new["ready"]
    assert all(old[k] == new[k] for k in ["containers"])
    assert timestamp(timeline["load_started_at"]) < timestamp(timeline["restart_requested_at"]) < timestamp(timeline["replacement_confirmed_at"])
    assert capture["page_loads"] == 1
    for stage,s in capture["scenes"].items():
        verify_png(folder/"screen",stage,s["png_sha256"])
    assert list(capture["scenes"]) == ["normal","warn","recovered"]
    baseline,warn,closed = (capture["scenes"][k] for k in ("normal","warn","recovered"))
    assert incident_id not in baseline["prior_ids"]
    assert any(c["pod_uid"]==old["uid"] and c["status"]=="NORMAL" for c in baseline["cpu_state"]["containers"])
    event, incident = closed["cpu_event"],closed["event"]
    assert read("open-before-restart.json")["recovered_at"] is None
    assert closed["frontend"]["status"]=="UP" and closed["container"]["pod_uid"]==new["uid"]
    assert all(r["event_id"]==incident_id for r in (event,incident,warn["event"],read("open-before-restart.json")))
    assert all(r["opened_at"]==event["opened_at"] for r in (incident,warn["event"],read("open-before-restart.json")))
    assert event["opening_sample_ids"] == warn["event"]["opening"]["sample_ids"]
    samples = read("cpu-history.json")["samples"]
    high = verify_proof(event,incident,samples,"opening")
    assert event["pod_uid"] == old["uid"] and event["closure_reason"] == incident["closure_reason"] == "pod_replaced"
    assert event["recovery_sample_ids"] == incident["recovery"]["sample_ids"] == []
    assert event["recovered_at"] == incident["recovered_at"]
    assert closed["panels"]["recovered"]["fields"]["closure_reason"] == "Pod 교체로 종료"
    assert closed["panels"]["recovered"]["fields"]["recovery"] == incident["recovery"]["summary"]
    proof = event["closure_evidence"]
    assert proof == incident["closure_evidence"] and proof["old_pod_uid"]==old["uid"] and proof["replacement_pod_uid"]==new["uid"]
    assert proof["replacement_node_id"]==new["node"] and proof["replacement_pod_name"]==new["name"]
    assert timestamp(event["opened_at"]) < timestamp(proof["replacement_created_at"]) <= timestamp(proof["inventory_observed_at"])
    assert timestamp(new["created_at"]) == timestamp(proof["replacement_created_at"])
    idx=read("final-incidents.json")
    assert sum(e["event_id"]==incident_id for e in idx["recent_recovered"]) == 1
    assert not any(e["event_id"]==incident_id for e in idx["open"])
    assert any(c["pod_uid"]==new["uid"] and c["status"]=="NORMAL" for c in closed["cpu_state"]["containers"])
    assert not any(c["pod_uid"]==old["uid"] for c in closed["cpu_state"]["containers"])
    transitions = [json.loads(line) for line in (folder/"pod-transitions.jsonl").read_text().splitlines()]
    assert transitions[-1]["pods"] == [new]
    matched, = read("agent-receipt.json")
    assert matched["http_status"]==200 and all(matched[k]==proof[k] for k in ("agent_id","boot_id","seq"))
    inventory = read("inventory-at-closure.json")
    assert inventory["resource_version"]==proof["resource_version"] and not any(p["uid"]==old["uid"] for p in inventory["pods"])
    replacement, = [p for p in inventory["pods"] if p["uid"]==new["uid"]]
    assert replacement["app"]=="frontend" and replacement["phase"]=="Running" and not replacement["deleting"]
    return dict(verified=True,event_id=incident_id,opened_at=event["opened_at"],closed_at=event["recovered_at"],
                old_pod_uid=old["uid"],replacement_pod_uid=new["uid"],opening_percent=[r["utilization_pct"] for r in high],
                closure_reason=event["closure_reason"],resource_version=proof["resource_version"],message_id=proof["message_id"],
                inventory_observed_at=proof["inventory_observed_at"],agent_seq=proof["seq"],normal_cpu_recovery_witnesses=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    print(json.dumps(verify(parser.parse_args().directory),indent=2,ensure_ascii=False))

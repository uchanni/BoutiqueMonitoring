"""Independently verify the two checkout routes from a single live E5 run."""
import hashlib
import json
import math
import struct
import sys
from datetime import datetime, timedelta
from pathlib import Path


def when(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def verify(folder):
    def read(name):
        return json.loads((folder / (name + ".json")).read_text())

    order = read("order")
    assert order["order_id"] and order["http_status"]["/cart/checkout"] == 200
    target, control = "shippingservice", "paymentservice"
    stages = ["normal", "delay", "delay-recovered", "blocked", "recovered"]
    scenes = {stage: read(stage) for stage in stages}
    assert len({s["html_sha256"] for s in scenes.values()}) == 1
    assert all(when(scenes[a]["end"]) < when(scenes[b]["end"]) for a,b in zip(stages,stages[1:]))
    for stage,scene in scenes.items():
        end = when(scene["end"])
        start = end - timedelta(seconds=300)
        assert scene["map"]["window_seconds"] == 300
        assert scene["end"] == scene["map"]["generated_at"] == scene["raw"]["generated_at"]
        png = (folder / (stage + ".png")).read_bytes()
        assert struct.unpack(">II", png[16:24]) == (1440,900)
        assert hashlib.sha256(png).hexdigest() == scene["png_sha256"]
        ship = scene["shipping"]
        assert ship["service_id"] == target and ship["source_id"] == "payment-probe" and ship["method"] == "tcp"
        assert ship["sample"]["ready_endpoints"] > 0 and ship["sample"]["probe_result"] == "success" and not ship["event_id"]
        assert timedelta(0) <= when(scene["summary_at"]) - when(ship["sample"]["observed_at"]) < timedelta(seconds=15)
        raw = scene["raw"]["path_samples"]
        assert {r["destination_id"] for r in raw} == {control,target}
        assert len({r["sample_id"] for r in raw}) == len(raw)
        for row in raw:
            assert row["source_id"] == "checkoutservice" and row["port"] == 50051 and row["method"] == "tcp_connect"
            assert start < when(row["observed_at"]) <= end and when(row["received_at"]) <= end
        for dst in [control,target]:
            rows = [r for r in raw if r["destination_id"] == dst]
            edge, = [e for e in scene["map"]["edges"] if (e["source"],e["destination"]) == ("checkoutservice",dst)]
            q = edge["quality"]
            assert q["destination_id"] == dst and q["source_id"] == "checkoutservice"
            sockets = [r for r in scene["raw"]["observations"] if (r["source"],r["destination"]) == ("checkoutservice",dst)]
            assert edge["observations"] == len(sockets) > 0
            assert all(r["bytes_sent"] > 0 and r["bytes_received"] > 0 for r in sockets)
            assert {r["source_pod_uid"] for r in sockets} == {rows[-1]["source_pod_uid"]}
            assert q["sample_ids"] == [r["sample_id"] for r in rows]
            lat = sorted(r["latency_ms"] for r in rows if r["result"] == "success")
            assert q["p95_ms"] == lat[math.ceil(.95*len(lat))-1]
            assert q["timeout_count"] == sum(r["result"] == "timeout" for r in rows)
            assert q["attempt_count"] == sum(r["result"] != "unknown" for r in rows)
            expected = {"delay":"WARN","blocked":"FAILED"}.get(stage,"NORMAL") if dst == target else "NORMAL"
            card, = [c for c in scene["cards"] if c["id"] == dst]
            assert card["visible"] and q["status"] == card["status"] == card["line"] == expected
            assert card["timeouts"] == f'{q["timeout_count"]} / {q["attempt_count"]}'
            if dst == control:
                assert q["open_event_ids"] == {}
        pay = scene["raw"]["payment_sample"]
        availability = scene["map"]["payment_availability"]
        assert availability["sample_id"] == pay["id"] and availability["status"] == "UP"
        assert pay["ready_endpoints"] > 0 and pay["probe_result"] == "success" and pay["source_id"] == "payment-probe"
        assert timedelta(0) <= end - when(pay["observed_at"]) < timedelta(seconds=15)
        independent, = [r for r in scene["state"]["paths"] if r["source_id"] == "payment-probe" and r["destination_id"] == control]
        assert independent["status"] == "NORMAL" and independent["result"] == "success"
    for onset,release,profile,rule in [("delay","delay-recovered","e3","path-latency-v1"),("blocked","recovered","e4","path-failure-v1")]:
        queue = read("queue-"+profile)
        assert queue["destination_id"] == target and queue["port"] == 50051 and queue["context"] == "e5-boutique"
        assert queue["before"] == queue["after"] and not queue["remaining_root_filters"]
        if profile == "e3":
            assert queue["delay_ms"] == 350
        else:
            assert queue["loss_percent"] == 100
        s = scenes[release]
        ident = scenes[onset]["events"][onset]
        ev, = [e for e in s["state"]["events"] if e["event_id"] == ident]
        assert ev["source_id"] == "checkoutservice" and ev["destination_id"] == target and ev["rule_version"] == rule
        assert when(queue["applied_at"]) <= when(ev["opened_at"]) <= when(scenes[onset]["end"])
        assert when(queue["restored_at"]) <= when(ev["recovered_at"]) <= when(s["end"])
        samples = {r["sample_id"]:r for r in s["raw"]["path_samples"]}
        for phase,ids in [("opening",ev["opening_sample_ids"]),("recovery",ev["recovery_sample_ids"])]:
            seq = [samples[i] for i in ids]
            assert len(seq) == (3 if phase=="opening" else 2)
            slots = [int(when(r["observed_at"]).timestamp())//5 for r in seq]
            assert slots == list(range(slots[0],slots[0]+len(seq)))
            for r in seq:
                assert r["voted"] and r["source_pod_uid"] == queue["pod_uid"] and r["destination_id"] == target
                if phase == "recovery":
                    assert r["result"] == "success" and r["latency_ms"] <= 250
                elif profile == "e3":
                    assert r["result"] == "success" and r["latency_ms"] > 250
                else:
                    assert r["result"] in ("timeout","error")
    final = scenes["recovered"]
    relevant = [e for e in final["state"]["events"] if e["source_id"] == "checkoutservice" and
                e["destination_id"] in (control,target) and scenes["normal"]["end"] < e["opened_at"] <= final["end"]]
    assert len(relevant) == 2 and {e["event_id"] for e in relevant} == set(final["events"].values())
    print(json.dumps(dict(verified=True, scenes=len(stages), events=final["events"], unexpected_events=0, missed_events=0)))


if __name__ == "__main__":
    verify(Path(sys.argv[1]))

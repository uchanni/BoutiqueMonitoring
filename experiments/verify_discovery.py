"""Recheck live L3 discovery and the microsecond on either side of expiry."""
import hashlib
import json
import struct
import sys
from datetime import datetime, timedelta
from pathlib import Path


def verify(folder):
    def load(name):
        return json.loads((folder / (name + ".json")).read_bytes())

    def instant(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    run = load("run")
    caller = run["caller"]
    assert run["loads"] == 1
    stages = [load(stage) for stage in ("before", "active", "expired")]
    base = {r["service_id"] for r in stages[0]["summary"]["services"]}
    assert len(base) == 10 and caller not in base
    pod = stages[0]["inventory"]["caller"]
    service = stages[0]["inventory"]["service"]
    for label, stage in zip(("before", "active", "expired"), stages):
        expected = label == "active"
        assert stage["inventory"]["caller"] == pod and pod["app"] == caller and pod["phase"] == "Running"
        assert stage["inventory"]["service"] == service and service["selector"]["app"] == caller
        assert {r["service_id"] for r in stage["summary"]["services"]} == base
        assert base <= set(stage["nodes"]) and (caller in stage["nodes"]) == expected
        assert {n["service_id"] for n in stage["map"]["nodes"]} == set(stage["nodes"])
        assert {tuple(e) for e in stage["edges"]} == {(e["source"], e["destination"]) for e in stage["map"]["edges"]}
        end = instant(stage["map"]["generated_at"])
        assert stage["raw"]["generated_at"] == stage["map"]["generated_at"] and stage["map"]["window_seconds"] == 300
        raw_rows = stage["raw"]["observations"]
        for r in raw_rows:
            assert end-timedelta(seconds=300) < instant(r["observed_at"]) <= end and instant(r["received_at"]) <= end
        assert any(r["source"] == caller and r["destination"] == "frontend" for r in raw_rows) == expected
        assert ([caller, "frontend"] in stage["edges"]) == expected
        img = (folder / (label + ".png")).read_bytes()
        assert hashlib.sha256(img).hexdigest() == stage["png_sha256"] and struct.unpack(">II", img[16:24]) == (1440, 900)
    proof = load("boundary")
    http = load("http")
    assert len(http) == 25 and all(r["status"] == 200 and r["bytes"] > 0 for r in http)
    local, = {(r["local"][0], r["local"][1]) for r in http}
    rows = proof["rows"]
    assert max(r["observed_at"] for r in rows) == proof["last"]
    assert instant(stages[-1]["map"]["generated_at"]) >= instant(proof["last"]) + timedelta(seconds=300)
    assert len(proof["boundary"]) == 2
    front = {(r["ip"], r["uid"]) for r in stages[1]["inventory"]["frontend"]}
    for r in rows:
        assert r["source"] == caller and r["destination"] == "frontend"
        assert (r["source_ip"], r["source_port"]) == local and r["source_ip"] == pod["ip"]
        assert r["source_pod_uid"] == pod["uid"] and (r["destination_ip"], r["destination_pod_uid"]) in front
        assert r["destination_port"] == 8080 and min(r["bytes_sent"], r["bytes_received"]) > 0
    edge = (caller, "frontend")
    for i, answer in enumerate(proof["boundary"]):
        end = instant(answer["end"])
        assert end == instant(proof["last"]) + timedelta(seconds=300, microseconds=i-1)
        assert (caller in {n["service_id"] for n in answer["map"]["nodes"]}) == (i == 0)
        assert (edge in {(e["source"], e["destination"]) for e in answer["map"]["edges"]}) == (i == 0)
        assert any((r["source"], r["destination"]) == edge for r in answer["raw"]["observations"]) == (i == 0)
        for r in answer["raw"]["observations"]:
            assert end-timedelta(seconds=300) < instant(r["observed_at"]) <= end and instant(r["received_at"]) <= end
    print(json.dumps(dict(caller=caller, uid=pod["uid"], socket_observations=len(rows),
                          http_success=len(http), last=proof["last"], boundary_utc=answer["end"], verified=True)))


if __name__ == "__main__":
    verify(Path(sys.argv[1]))

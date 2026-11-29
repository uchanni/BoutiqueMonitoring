"""Replay a synthetic long-lived cart outage via the public API and a disk-backed temporary SQLite DB."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time

from fastapi.testclient import TestClient

from src.collector.main import create_app


def run(database):
    start = datetime(2026, 11, 30, tzinfo=timezone.utc)
    now = start
    week = timedelta(days=7)
    us = timedelta(microseconds=1)
    trace = {"type": "synthetic_clock", "posts": [], "stages": {}}
    source = "payment-probe"
    originals = {}
    ids = {}

    def server():
        return TestClient(create_app(database, clock=lambda: now))

    def incident_list():
        response = api.get("/api/v1/incidents?kind=availability")
        response.raise_for_status()
        return response.json()

    def detail(service, sample_id):
        response = api.get(f"/api/v1/services/{service}/samples/{sample_id}")
        return {"http": response.status_code, "body": response.json()}

    def post(label, service, result):
        seq = len(originals) + 1
        body = dict(service_id=service, agent_id="retention-agent", boot_id="retention-boot", seq=seq,
                    observed_at=now.isoformat(), source_id=source, ready_endpoints=int(result=="success"),
                    probe_result=result, latency_ms=1.25 if result=="success" else None)
        response = api.post("/api/v1/service-samples", json=body)
        response.raise_for_status()
        summary = api.get("/api/v1/services/summary")
        summary.raise_for_status()
        sample, = [r["sample"] for r in summary.json()["services"] if r["service_id"]==service]
        assert sample["seq"]==seq and response.json()["result"]=="evaluated"
        ids[label] = (service,sample["sample_id"])
        raw = detail(*ids[label])
        assert raw["http"] == 200 and all(raw["body"][k]==v for k,v in body.items() if k!="observed_at")
        assert datetime.fromisoformat(raw["body"]["observed_at"]) == now
        originals[label] = raw
        trace["posts"].append({"label":label,"request":body,"response":response.json(),"original":raw["body"]})

    def stage(name, kept, phase):
        incidents = incident_list()
        raw = {k:detail(*key) for k,key in ids.items()}
        with closing(sqlite3.connect(f"file:{database}?mode=ro",uri=True)) as db:
            persisted = db.execute("SELECT service_id,id FROM service_samples ORDER BY id").fetchall()
            events = db.execute("SELECT event_id,recovered_at FROM service_events ORDER BY event_id").fetchall()
        trace["stages"][name] = dict(clock=now.isoformat(), incidents=incidents, sample_endpoints=raw,
                                      sqlite_sample_ids=persisted,sqlite_events=events)
        assert set(persisted) == {ids[label] for label in kept}, f"{name}: SQLite rows {persisted}, expected {kept}"
        for label,answer in raw.items():
            if label in kept:
                assert answer == originals[label], f"{name}: original body changed for {label}"
            else:
                assert answer["http"] == 404, (name,label,answer)
        expected_count = int(phase!="expired")
        assert len(events)==expected_count
        assert incidents["open_count"]==int(phase=="open") and incidents["recovered_count"]==int(phase=="closed")
        if not expected_count:
            return
        event, = incidents["open"] + incidents["recent_recovered"]
        assert event["event_id"]==events[0][0]==incident_id and event["service_ids"]==["cartservice"]
        assert event["opened_at"]==opened_at
        assert event["opening"]["sample_ids"]==[ids[k][1] for k in opening]
        for proof in opening:
            assert "Ready 0 / "+originals[proof]["body"]["probe_result"] in event["opening"]["summary"]
        assert "결측" not in event["opening"]["summary"]
        if phase=="open":
            assert event["recovered_at"] is None and event["recovery"] is None
        else:
            assert event["recovered_at"]==events[0][1] and datetime.fromisoformat(event["recovered_at"])==closed_at
            assert event["recovery"]["sample_ids"]==[ids[k][1] for k in recovery]
            assert "Ready 1 / success" in event["recovery"]["summary"] and "결측" not in event["recovery"]["summary"]

    opening = ["first","middle","third"]
    recovery = ["first_good","second_good"]
    witnesses = opening+recovery
    with server() as api:
        post("ordinary","cartservice","success")
        for i,(label,result) in enumerate(zip(opening,["error","timeout","error"]),1):
            now = start+timedelta(seconds=i*5)
            post(label,"cartservice",result)
            if label=="middle":
                post("other_service_same_slot","shippingservice","timeout")
        opened, = incident_list()["open"]
        incident_id,opened_at = opened["event_id"],opened["opened_at"]
        stage("opened",list(ids),"open")
        now += week + timedelta(seconds=5)
        # Wait for the real maintenance worker to prune an unrelated aged row.
        deadline=time.monotonic()+6
        while detail(*ids["ordinary"])["http"]==200:
            if time.monotonic()>=deadline:
                raise TimeoutError("periodic retention did not remove ordinary sample")
            time.sleep(0.1)
        stage("open_after_periodic_maintenance",opening,"open")
    with server() as api:
        stage("open_after_restart",opening,"open")
        post(recovery[0],"cartservice","success")
        stage("one_good_vote",opening+recovery[:1],"open")
    now += timedelta(seconds=5)
    with server() as api:
        post(recovery[1],"cartservice","success")
        closed_at = now
        stage("closed",witnesses,"closed")
    now = closed_at + week
    with server() as api:
        stage("closed_exactly_seven_days",witnesses,"closed")
    now += us
    with server() as api:
        stage("closed_seven_days_plus_one_microsecond",[],"expired")
    trace.update(verified=True,event_id=incident_id)
    return trace


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,help="new JSON evidence file")
    args=parser.parse_args()
    if not __debug__:
        parser.error("Run with assertions enabled")
    with TemporaryDirectory() as d:
        report=run(Path(d)/"collector.sqlite3")
    if args.out:
        with args.out.open("x") as f:
            json.dump(report,f,ensure_ascii=False,indent=2)
            f.write("\n")
    print(json.dumps({"verified":report["verified"],"event_id":report["event_id"],"stages":list(report["stages"])},ensure_ascii=False))

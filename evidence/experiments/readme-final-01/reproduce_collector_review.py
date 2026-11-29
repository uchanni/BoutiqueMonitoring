"""Run from the repository root with PYTHONPATH=. and the Collector test dependencies."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.main import create_app


def reproduce(path):
    start = datetime(2026, 11, 30, tzinfo=timezone.utc)
    now = start
    requests = []

    def post(route, body):
        response = api.post("/api/v1/" + route, json=body)
        response.raise_for_status()
        requests.append({"route": route, "body": body, "result": response.json()})

    def get(route):
        response = api.get("/api/v1/" + route)
        response.raise_for_status()
        return response.json()

    def server():
        return TestClient(create_app(path, clock=lambda: now))

    with server() as api:
        for i in range(6):
            now = start + timedelta(seconds=5*i)
            uid = "original" if i < 3 else "replacement"
            envelope = {"node_id": "worker", "agent_id": "worker", "boot_id": "boot",
                        "observed_at": now.isoformat()}
            post("heartbeats", dict(envelope, seq=2*i))
            cpu = {"namespace": "boutique", "service_id": "frontend", "pod_uid": uid,
                   "pod_name": "frontend-" + uid, "container_name": "server",
                   "container_started_at": (start + timedelta(seconds=-100 if i < 3 else 13)).isoformat(),
                   "cpu_observed_at": now.isoformat(), "cpu_limit_cores": 0.2,
                   "cpu_cores": 0.16 if i < 3 else 0.01}
            post("resource-snapshots", dict(envelope, seq=2*i+1, resources=[], container_cpu=[cpu]))
            if i < 3:
                post("service-samples", {"service_id": "cartservice", "seq": i, "agent_id": "probe",
                     "boot_id": "boot", "source_id": "payment-probe", "observed_at": now.isoformat(),
                     "ready_endpoints": 0, "probe_result": "timeout", "latency_ms": None})
        current = get("cpu-state")
        incidents = get("incidents?kind=cpu")
        before = get("incidents?kind=availability")
    now += timedelta(days=7, seconds=1)
    with server() as api:  # Startup runs the production retention pass.
        after = get("incidents?kind=availability")
        detail_statuses = {
            i: api.get(f"/api/v1/services/cartservice/samples/{i}").status_code
            for i in before["open"][0]["opening"]["sample_ids"]
        }
    assert [(c["pod_uid"], c["status"]) for c in current["containers"]] == [("replacement", "NORMAL")]
    assert incidents["open_count"] == 1 and "original" in incidents["open"][0]["target"]
    assert before["open"][0]["event_id"] == after["open"][0]["event_id"]
    assert before["open"][0]["opening"]["sample_ids"] == [1, 2, 3]
    assert after["open"][0]["opening"]["sample_ids"] == [1, 3]
    assert "0/3" in after["open"][0]["opening"]["summary"] and set(detail_statuses.values()) == {404}
    return {"input_source": "synthetic", "requests": requests, "query_before_restart": requests[-1]["body"]["observed_at"],
            "query_after_restart": now.isoformat(), "cpu_state": current, "cpu_incidents": incidents,
            "availability_before": before, "availability_after": after, "sample_http_status_after": detail_statuses}


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        print(json.dumps(reproduce(Path(temp)/"collector.db"), ensure_ascii=False, indent=2))

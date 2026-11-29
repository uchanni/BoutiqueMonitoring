"""Restart and expire a real temporary SQLite DB through the public service APIs."""

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.agent.service_catalog import SERVICES
from src.collector.common import RETENTION
from src.collector.main import create_app


class ServiceRetentionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / "collector.db"
        self.now = datetime(2026, 11, 30, tzinfo=timezone.utc)
        self.seq = 0

    def server(self):
        return TestClient(create_app(self.path, clock=lambda: self.now))

    def sample(self, service, result, ready):
        self.seq += 1
        return {
            "service_id": service,
            "agent_id": "agent",
            "boot_id": "boot",
            "seq": self.seq,
            "source_id": "payment-probe",
            "observed_at": self.now.isoformat(),
            "ready_endpoints": ready,
            "probe_result": result,
            "latency_ms": 1 if result == "success" else None,
        }

    def write(self, api, body, expected="evaluated"):
        response = api.post("/api/v1/service-samples", json=body)
        self.assertEqual(response.json(), {"result": expected})

    def events(self, api, phase):
        return {e["target"]: e for e in api.get("/api/v1/incidents?kind=availability").json()[phase]}

    def raw(self, api, svc, ids):
        rows = []
        for i in ids:
            resp = api.get(f"/api/v1/services/{svc}/samples/{i}")
            resp.raise_for_status()
            s = resp.json()
            rows.append((s["ready_endpoints"], s["probe_result"]))
        return rows

    def test_all_nine_long_incidents_then_recovery_expiry(self):
        names = [s for s in SERVICES if s != "paymentservice"]
        with self.server() as api:
            for result in ("error", "timeout", "error"):
                for name in names:
                    self.write(api, self.sample(name, result, 0))
                self.now += timedelta(seconds=5)
            original = self.events(api, "open")
            self.assertEqual(set(original), set(names))
            extra = self.sample(names[0], "unknown", None)
            self.write(api, extra)
            retry = self.sample(names[0], "error", 0)
            self.write(api, retry, "stored")  # duplicate slot and different key
            self.now += RETENTION + timedelta(seconds=1)
        with self.server() as api:
            self.write(api, extra, "expired")
            self.write(api, retry, "expired")
            for svc, item in self.events(api, "open").items():
                self.assertEqual(item, original[svc])
                self.assertEqual(
                    self.raw(api, svc, item["opening"]["sample_ids"]),
                    [(0, "error"), (0, "timeout"), (0, "error")],
                )
                body = self.sample(svc, "success", 1)
                self.write(api, body)
                self.write(api, body, "duplicate")
        self.now += timedelta(seconds=6)
        with self.server() as api:
            for name in names:
                body = self.sample(name, "success", 2)
                body["observed_at"] = (self.now - timedelta(seconds=1)).isoformat()
                self.write(api, body)
            closed = self.events(api, "recent_recovered")
            self.assertEqual(set(closed), set(names))
        self.now += RETENTION
        with self.server() as api:
            self.assertEqual(self.events(api, "recent_recovered"), closed)
            for name, e in closed.items():
                self.assertEqual(e["event_id"], original[name]["event_id"])
                self.assertEqual(e["opening"], original[name]["opening"])
                self.raw(api, name, e["opening"]["sample_ids"])
                self.assertEqual(
                    self.raw(api, name, e["recovery"]["sample_ids"]), [(1, "success"), (2, "success")]
                )
            self.write(api, body, "duplicate")
        self.now += timedelta(microseconds=1)
        with self.server() as api:
            self.assertEqual(self.events(api, "recent_recovered"), {})
            self.write(api, body, "expired")
            with closing(sqlite3.connect(self.path)) as db, db:
                for table in ("service_samples", "service_events"):
                    self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_partial_legacy_evidence_and_missing_surrogate_ids(self):
        with self.server() as api:
            for result in ("error", "timeout", "error"):
                self.write(api, self.sample("cartservice", result, 0))
                self.now += timedelta(seconds=5)
            item = self.events(api, "open")["cartservice"]
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM service_samples WHERE id IN (1,2)")
        self.now += RETENTION
        with self.server() as api:
            old = self.events(api, "open")["cartservice"]
            self.assertEqual(old["event_id"], item["event_id"])
            self.assertEqual(old["opening"]["sample_ids"], [1, 3])
            self.assertIn("1/3", old["opening"]["summary"])
            self.assertEqual(api.get("/api/v1/services/cartservice/samples/1").status_code, 404)
            self.assertEqual(self.raw(api, "cartservice", [3]), [(0, "error")])

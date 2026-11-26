"""Payment maintenance, idempotency and E2 evidence using a restartable SQLite DB."""

import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.common import RETENTION, utc_text
from src.collector.main import SCHEMA, create_app
from src.collector.resources import maintain


class PaymentRetentionTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "existing.db"
        self.start = datetime(2026, 11, 26, tzinfo=timezone.utc)
        self.now = self.start

    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA foreign_keys=ON")
        db.row_factory = sqlite3.Row
        return db

    def server(self):
        return TestClient(create_app(self.path, clock=lambda: self.now))

    def body(self, seq, result="success", **extra):
        return {
            "agent_id": "probe",
            "boot_id": "boot",
            "seq": seq,
            "source_id": "payment-probe",
            "ready_endpoints": int(result == "success"),
            "probe_result": result,
            "latency_ms": 1 if result == "success" else None,
            "observed_at": utc_text(self.now),
            **extra,
        }

    def post(self, client, body, result="evaluated"):
        response = client.post("/api/v1/payment-samples", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"], result)

    def ids(self):
        with closing(self.connect()) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return [r[0] for r in db.execute("SELECT id FROM samples ORDER BY id")]

    def sweep(self):
        maintain(self.connect, lambda: self.now)

    def test_observation_cutoff_and_expired_retries(self):
        with self.server() as api:
            edge = self.now - RETENTION
            us = timedelta(microseconds=1)
            ancient = self.body(1, observed_at=utc_text(edge - us))
            boundary = self.body(2, observed_at=utc_text(edge))
            self.post(api, ancient, "expired")
            self.post(api, boundary, "stored")
            self.post(api, self.body(3, observed_at=utc_text(edge + us)), "stored")
            self.sweep()
            self.assertEqual(self.ids(), [1, 2])
            self.post(api, boundary, "duplicate")
            self.now += us
            self.sweep()
            self.assertEqual(self.ids(), [2])
            self.post(api, boundary, "expired")
            self.post(api, ancient, "expired")
            self.assertEqual(api.get("/api/v1/services/paymentservice/samples/1").status_code, 404)

    def test_open_and_retained_event_keeps_all_five_witnesses_across_restart(self):
        with self.server() as api:
            first = self.body(1, "error")
            self.post(api, first)
            self.post(api, self.body(2, "error"), "stored")  # same slot, independent ID
            self.now += timedelta(seconds=5)
            self.post(api, self.body(3, "timeout"))
            self.post(api, self.body(4, "error", source_id="other"), "stored")
        with self.server() as api:
            self.now += timedelta(seconds=5)
            self.post(api, self.body(5, "error"))
            self.now += timedelta(seconds=5)
            self.post(api, self.body(6, "error"))
            self.now += timedelta(seconds=5)
            self.post(api, self.body(7, "timeout"))
            self.now += timedelta(seconds=5)
            self.post(api, self.body(8, "unknown"))
            (opened,) = api.get("/api/v1/incidents?kind=availability").json()["open"]
            self.assertEqual(opened["opening"]["sample_ids"], [1, 3, 5])
            incident_id = opened["event_id"]

        self.now += RETENTION + timedelta(seconds=5)
        with self.server() as api:
            self.assertEqual(self.ids(), [1, 3, 5, 7])
            self.assertEqual(api.get("/api/v1/payment-state").json()["status"], "UNKNOWN")
            self.post(api, first, "duplicate")
            self.assertEqual(
                api.post("/api/v1/payment-samples", json={**first, "probe_result": "timeout"}).status_code, 409
            )
            self.post(api, self.body(9))
            self.assertEqual(api.get("/api/v1/incidents").json()["open_count"], 1)
        with self.server() as api:
            self.now += timedelta(seconds=6)
            self.post(api, self.body(10, observed_at=utc_text(self.now - timedelta(seconds=1))))
            close_at = self.now
            (item,) = api.get("/api/v1/incidents").json()["recent_recovered"]
            self.assertEqual((item["event_id"], item["recovered_at"]), (incident_id, utc_text(close_at)))
            self.assertEqual(item["recovery"]["sample_ids"], [9, 10])

        self.now = close_at + RETENTION
        with self.server() as api:
            self.assertEqual(self.ids(), [1, 3, 5, 7, 9, 10])
            (preserved,) = api.get("/api/v1/incidents").json()["recent_recovered"]
            self.assertEqual((preserved["opening"], preserved["recovery"]), (item["opening"], item["recovery"]))
            self.assertTrue(
                all(
                    api.get(f"/api/v1/services/paymentservice/samples/{i}").status_code == 200
                    for i in [1, 3, 5, 9, 10]
                )
            )
            self.now += timedelta(microseconds=1)
            self.sweep()
            self.assertEqual(self.ids(), [])
            self.assertEqual(api.get("/api/v1/payment-state").json()["events"], [])
            self.assertEqual(api.get("/api/v1/incidents").json()["recovered_count"], 0)

    def test_migrate_empty_and_restart_preserves_global_id_high_water(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            expired = self.start - RETENTION - timedelta(seconds=5)
            db.execute(
                """INSERT INTO samples VALUES (500,'old','boot',1,'payment-probe',?,?,1,'success',5,?,1)""",
                (utc_text(expired), utc_text(expired), int(expired.timestamp()) // 5),
            )
        with self.server() as api:
            self.assertEqual(self.ids(), [])
            body = {**self.body(1), "service_id": "frontend"}
            api.post("/api/v1/service-samples", json=body).raise_for_status()
            self.assertEqual(api.get("/api/v1/services/frontend/samples/501").status_code, 200)
            self.post(api, self.body(2))
            self.assertEqual(self.ids(), [502])
        self.now += RETENTION + timedelta(seconds=1)
        with self.server() as api:
            self.assertEqual(self.ids(), [])
            self.assertEqual(api.get("/api/v1/services/frontend/samples/501").status_code, 404)
            self.post(api, self.body(3))
            self.assertEqual(self.ids(), [503])

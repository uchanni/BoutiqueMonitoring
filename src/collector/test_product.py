"""Regression tests for product-flow probes and overview snapshots."""
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.main import create_app


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "data.db"
        self.now = datetime(2026, 11, 29, tzinfo=timezone.utc)
        self.client = self.enterContext(self.server())

    def server(self):
        return TestClient(create_app(self.path, clock=lambda: self.now))

    def body(self, seq=1, **updates):
        return dict(agent_id="product-probe/pod-1", boot_id="boot", seq=seq, source_id="product-probe",
                    product_id="OLJCESPC7Z", observed_at=(self.now-timedelta(milliseconds=60)).isoformat(),
                    finished_at=self.now.isoformat(), duration_ms=60, http_status=200, body_verified=True,
                    result="success", reason=None) | updates

    def send(self, body):
        return self.client.post("/api/v1/product-samples", json=body)

    def summary(self):
        return self.client.get("/api/v1/services/summary").json()

    def test_same_ten_counts_independent_of_failed_product_then_recent_failure(self):
        before = self.summary()
        self.assertEqual(before["product_check"]["reason"], "no_sample")
        self.assertIsNone(before["product_check"]["http_status"])
        failed = self.body(http_status=500, body_verified=False, result="http_error", reason="could not retrieve cart")
        first = self.send(failed).json()
        self.assertEqual(first["result"], "stored")
        self.assertEqual(self.send(failed).json(), {"result":"duplicate","sample_id":first["sample_id"]})
        self.assertEqual(self.send(dict(failed, http_status=502)).status_code, 409)
        state = self.summary()
        self.assertEqual(state["counts"], before["counts"])
        self.assertEqual(len(state["services"]), 10)
        q = state["product_check"]
        self.assertEqual((q["status"],q["http_status"],q["error"]), ("FAILURE",500,"could not retrieve cart"))
        self.assertEqual(q["window"], dict(seconds=300,attempts=1,failures=1,last_failure_at=q["finished_at"]))
        self.now += timedelta(seconds=5)
        self.send(self.body(seq=2)).raise_for_status()
        success = self.summary()["product_check"]
        self.assertEqual(success["status"], "SUCCESS")
        self.assertEqual(success["window"]["failures"], 1)
        self.now += timedelta(seconds=15)
        stale = self.summary()["product_check"]
        self.assertEqual((stale["status"], stale["reason"], stale["http_status"]), ("UNKNOWN","stale",200))
        self.now += timedelta(seconds=280)
        self.assertEqual(self.summary()["product_check"]["window"], dict(seconds=300,attempts=1,failures=0,last_failure_at=None))

    def test_frozen_late_arrival_restart_expiry(self):
        old = self.body(http_status=None, body_verified=False, result="timeout", reason="request timeout")
        self.now += timedelta(seconds=2)
        self.send(self.body(seq=2)).raise_for_status()
        original = self.summary()
        frozen = {"end":original["generated_at"]}
        self.now += timedelta(seconds=1)
        self.send(old).raise_for_status()
        self.assertEqual(self.client.get("/api/v1/product-state", params=frozen).json(), original["product_check"])
        self.assertEqual(self.summary()["product_check"]["window"]["attempts"], 2)
        self.assertEqual(self.summary()["product_check"]["status"], "SUCCESS")
        with self.server() as restarted:
            self.assertEqual(restarted.get("/api/v1/product-state", params=frozen).json(), original["product_check"])
        self.now += timedelta(days=8)
        with self.server() as restarted:
            self.assertEqual(restarted.get("/api/v1/product-state").json()["reason"], "no_sample")
            self.assertEqual(restarted.post("/api/v1/product-samples",json=old).json()["result"], "expired")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM product_samples").fetchone()[0], 0)

    def test_partial_response_invalid_form_and_impossible_results(self):
        for seq,result in enumerate(("timeout","transport_error","invalid_body")):
            self.send(self.body(seq=seq, result=result, body_verified=False, reason="incomplete product page")).raise_for_status()
            state = self.summary()["product_check"]
            self.assertEqual((state["status"], state["http_status"], state["result"]),("FAILURE",200,result))
            self.now += timedelta(seconds=1)
        for bad in ({"body_verified":False},{"duration_ms":-1},{"http_status":500},{"source_id":"other"},
                    {"finished_at":(self.now-timedelta(seconds=1)).isoformat()},
                    {"finished_at":(self.now+timedelta(seconds=6)).isoformat()}):
            self.assertEqual(self.send(self.body(seq=10, **bad)).status_code,422)

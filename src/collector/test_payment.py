import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.collector.main import create_app


class PaymentApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "payment.sqlite3"
        self.start = datetime(2026, 11, 24, 3, tzinfo=timezone.utc)
        self.now = self.start
        self.restart()

    def restart(self):
        if hasattr(self, "client"):
            self.client.__exit__(None, None, None)
        else:
            self.addCleanup(lambda: self.client.__exit__(None, None, None))
        self.client = TestClient(create_app(self.path, clock=lambda: self.now))
        self.client.__enter__()

    def sample(self, seq, slot, ready=0, probe="error", **changes):
        observed = self.start + timedelta(seconds=5 * slot)
        self.now = max(self.now, observed + timedelta(milliseconds=100))
        return dict(dict(agent_id="worker-a", boot_id="boot-a", source_id="payment-probe",
                         seq=seq, observed_at=observed.isoformat(), ready_endpoints=ready,
                         probe_result=probe, latency_ms=1.5), **changes)

    def post(self, body):
        return self.client.post("/api/v1/payment-samples", json=body)

    def send(self, *args, **kwargs):
        response = self.post(self.sample(*args, **kwargs))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def state(self):
        response = self.client.get("/api/v1/payment-state")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_restart_during_opening_and_recovery_then_recurrence(self):
        self.assertEqual(self.state(), dict(service_id="paymentservice", status="UNKNOWN",
                                           last_observed_at=None, events=[]))
        self.send(0, 0, 2, "success")
        self.assertEqual(self.state()["status"], "UP")
        self.send(1, 1)
        self.send(2, 2, probe="timeout")
        self.assertEqual(self.state()["events"], [])
        self.restart()
        self.send(3, 3)
        event = self.state()["events"][0]
        self.assertEqual(self.state()["status"], "DOWN")
        self.assertEqual(event["severity"], "CRITICAL")
        self.assertIsNone(event["recovered_at"])
        self.assertEqual(datetime.fromisoformat(event["opened_at"].replace("Z", "+00:00")), self.now)
        self.send(4, 4)
        self.send(5, 5, 1, "success")
        self.restart()
        self.assertEqual(self.state()["status"], "DOWN")
        self.send(6, 6, 1, "success")
        recovered = self.state()["events"][0]
        self.assertEqual(self.state()["status"], "UP")
        self.assertEqual(recovered["event_id"], event["event_id"])
        self.assertEqual(datetime.fromisoformat(recovered["recovered_at"].replace("Z", "+00:00")), self.now)
        self.send(7, 7, 1, "success")
        self.assertEqual(self.state()["events"], [recovered])
        for i in (8, 9, 10):
            self.send(i, i)
        events = self.state()["events"]
        self.assertEqual(len(events), 2)
        self.assertIsNone(events[0]["recovered_at"])
        self.assertNotEqual(events[0]["event_id"], recovered["event_id"])
        self.assertEqual(events[1], recovered)

    def test_duplicate_conflict_slot_and_non_designated_source(self):
        sample = self.sample(1, 0)
        with ThreadPoolExecutor(max_workers=4) as workers:
            results = list(workers.map(self.post, [sample] * 4))
        self.assertCountEqual([r.json()["result"] for r in results], ["evaluated"] + ["duplicate"] * 3)
        self.assertEqual(self.post(dict(sample, ready_endpoints=2)).status_code, 409)
        self.assertEqual(self.send(1, 0, agent_id="worker-b"), "stored")
        self.assertEqual(self.send(1, 1, boot_id="boot-b", source_id="checkout-probe"), "stored")
        self.send(2, 1)
        self.assertEqual(self.state()["events"], [])
        self.send(3, 2)
        self.assertEqual(self.state()["status"], "DOWN")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*), sum(voted) FROM samples").fetchone(), (5, 3))

    def test_incomplete_conflicting_and_missing_slots_interrupt_streaks(self):
        for i, (ready, probe) in enumerate([
            (0, "error"), (0, "timeout"), (None, "error"), (0, "error"),
            (0, "success"), (0, "error"), (0, "unknown"), (1, "error"),
        ]):
            self.send(i, i, ready, probe)
        self.send(8, 8)
        self.send(10, 10)
        self.assertEqual(self.send(9, 9), "stored")
        self.send(11, 11)
        self.assertEqual(self.state()["events"], [])
        self.send(12, 12)
        self.send(13, 13, 1, "success")
        self.send(14, 14, None, "success")
        self.assertEqual(self.state()["status"], "UNKNOWN")
        self.send(15, 15, 1, "success")
        self.assertIsNone(self.state()["events"][0]["recovered_at"])
        self.send(16, 16, 1, "success")
        self.assertEqual(self.state()["status"], "UP")

    def test_aged_sample_preserved_without_voting_and_idle_status_expires(self):
        self.send(1, 0, 1, "success")
        self.now = self.start + timedelta(seconds=20)
        self.assertEqual(self.state()["status"], "UNKNOWN")
        self.assertEqual(self.send(2, 1), "stored")
        self.send(3, 4)
        self.send(4, 5)
        self.assertEqual(self.state()["events"], [])
        self.send(5, 6)
        event = self.state()["events"][0]
        self.now += timedelta(seconds=15)
        self.assertEqual(self.state()["status"], "UNKNOWN")
        self.assertEqual(self.state()["events"], [event])

    def test_invalid_payload_and_future_timestamp_do_not_poison_slot(self):
        sample = self.sample(1, 0)
        for changes in (dict(seq=True), dict(ready_endpoints=-1), dict(probe_result="ok"),
                        dict(observed_at="2026-11-24T03:00:00"),
                        dict(observed_at="2027-01-01T00:00:00Z"), dict(latency_ms=-1)):
            self.assertEqual(self.post(dict(sample, **changes)).status_code, 422)
        self.assertIsNone(self.state()["last_observed_at"])
        self.assertEqual(self.post(sample).json()["result"], "evaluated")

    def test_root_serves_single_dashboard_file_when_available(self):
        dashboard = Path(self.temp.name) / "index.html"
        with patch("src.collector.main.DASHBOARD", dashboard):
            self.assertEqual(self.client.get("/").status_code, 404)
            dashboard.write_text("<title>결제</title>", encoding="utf-8")
            result = self.client.get("/")
            self.assertEqual(result.status_code, 200)
            self.assertIn("text/html", result.headers["content-type"])
            self.assertEqual(result.text, "<title>결제</title>")

    def test_overview_and_payment_routes_serve_distinct_dashboards(self):
        for route, api in (("/", "/api/v1/services/summary"), ("/payment", "/api/v1/payment-state")):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertIn(api, response.text)
                self.assertEqual(response.headers["Cache-Control"], "no-cache")

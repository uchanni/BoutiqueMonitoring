import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import create_app


class PathApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "collector.db"
        self.base = datetime(2026, 11, 25, tzinfo=timezone.utc)
        self.now = self.base
        self.client = None
        self.restart()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))

    def restart(self):
        if self.client:
            self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.path, clock=lambda: self.now))
        self.client.__enter__()

    def stamp(self, t):
        return utc_text(self.base + timedelta(seconds=t))

    def sample(self, t, latency=251, source="checkoutservice", **changes):
        return dict(
            {
                "agent_id": source,
                "boot_id": "a",
                "seq": t + 1000,
                "source_id": source,
                "source_pod_uid": source + "-pod",
                "destination_id": "paymentservice",
                "port": 50051,
                "method": "tcp_connect",
                "observed_at": self.stamp(t),
                "result": "success",
                "latency_ms": latency,
            },
            **changes,
        )

    def post(self, body):
        return self.client.post("/api/v1/path-samples", json=body)

    def send(self, t, latency=251, **changes):
        self.now = max(self.now, self.base + timedelta(seconds=t))
        response = self.post(self.sample(t, latency, **changes))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def state(self):
        r = self.client.get("/api/v1/path-state")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def history(self, **params):
        r = self.client.get("/api/v1/path-history", params=params)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["samples"]

    def test_exact_threshold_isolation_evidence_and_restart(self):
        self.send(0, 250)
        self.send(5, 250.000001)
        self.send(10, 330)
        self.send(10, 1, source="payment-probe")
        self.assertFalse(self.state()["events"])
        self.restart()
        self.send(15, 251)
        self.send(15, 250, source="payment-probe")
        state = self.state()
        event = state["events"][0]
        self.assertEqual(
            [(p["source_id"], p["status"]) for p in state["paths"]],
            [("checkoutservice", "WARN"), ("payment-probe", "NORMAL")],
        )
        self.assertEqual(event["opened_at"], self.stamp(15))
        self.assertEqual(event["severity"], "WARNING")
        self.assertIsNone(event["recovered_at"])
        self.send(20, 251)
        self.send(20, 1, source="payment-probe")
        self.send(25, 250)
        self.restart()
        self.assertIsNone(self.state()["events"][0]["recovered_at"])
        self.send(30, 0.1)
        self.send(35, 2)
        closed = self.state()["events"]
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["event_id"], event["event_id"])
        self.assertEqual(closed[0]["recovered_at"], self.stamp(30))
        rows = {r["sample_id"]: r for r in self.history(source_id="checkoutservice")}
        self.assertEqual(
            [rows[i]["observed_at"] for i in event["opening_sample_ids"]], [self.stamp(t) for t in (5, 10, 15)]
        )
        self.assertEqual(
            [rows[i]["observed_at"] for i in closed[0]["recovery_sample_ids"]], [self.stamp(t) for t in (25, 30)]
        )
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["events"], [])
        self.assertEqual(self.state()["paths"][0]["status"], "NORMAL")

    def test_concurrent_retry_conflict_and_late_slot(self):
        body = self.sample(0)
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(self.post, [body] * 4))
        self.assertCountEqual([r.json()["result"] for r in replies], ["evaluated"] + ["duplicate"] * 3)
        self.assertEqual(self.post(dict(body, latency_ms=0.1)).status_code, 409)
        self.assertEqual(self.post(dict(body, destination_id="other")).status_code, 409)
        self.assertEqual(self.send(1, seq=9999), "stored")
        self.send(10)
        self.assertEqual(self.send(5), "stored")
        self.send(15)
        self.assertFalse(self.state()["events"])
        self.send(20)
        self.assertEqual(len(self.state()["events"]), 1)
        self.assertEqual(len(self.history(start=self.stamp(0), end=self.stamp(10))), 3)
        self.assertEqual(self.history(source_id="payment-probe"), [])
        self.assertEqual(len(self.state()["paths"]), 1)

    def test_timeout_unknown_and_warmup_after_source_replacement(self):
        for t in (0, 5):
            self.send(t)
        self.send(10, None, result="unknown")
        self.send(15)
        self.send(20, None, result="error")
        self.send(25)
        self.send(30, None, result="timeout")
        self.assertEqual(self.state()["paths"][0]["status"], "UNKNOWN")
        self.send(35)
        self.send(40)
        self.send(45, boot_id="b")
        self.assertEqual(self.send(50, boot_id="a"), "stored")
        self.send(50, boot_id="b", seq=1051)
        self.assertFalse(self.state()["events"])
        self.send(55, boot_id="b", seq=1056, source_pod_uid="replacement")
        self.send(60, boot_id="b", seq=1061, source_pod_uid="replacement")
        self.assertFalse(self.state()["events"])
        self.send(65, boot_id="b", seq=1066, source_pod_uid="replacement")
        self.assertEqual(self.state()["paths"][0]["status"], "WARN")
        self.now += timedelta(seconds=15)
        self.assertEqual(self.state()["paths"][0]["status"], "UNKNOWN")
        self.assertEqual(len(self.state()["events"]), 1)

    def test_window_nearest_rank_timeouts_and_unknown_denominator(self):
        # At t=900 the successful outlier at t=0 is outside the trailing window.
        self.send(0, 999)
        for i in range(1, 21):
            self.send(i * 5, i)
        self.send(110, None, result="timeout")
        self.send(115, None, result="error")
        self.send(120, None, result="unknown")
        self.send(900, None, source="payment-probe", result="timeout")
        paths = self.state()["paths"]
        self.assertEqual(paths[0]["p95_ms"], 19)
        self.assertEqual((paths[0]["attempt_count"], paths[0]["timeout_count"]), (22, 1))
        self.assertAlmostEqual(paths[0]["error_rate"], 2 / 22)
        self.assertIsNone(paths[1]["p95_ms"])
        self.assertEqual(paths[1]["error_rate"], 1)
        self.now += timedelta(minutes=15)
        self.assertIsNone(self.state()["paths"][1]["error_rate"])
        self.assertIsNone(self.state()["paths"][1]["p95_ms"])

    def test_expiration_after_restart_and_existing_service_data(self):
        payment = {
            "agent_id": "n",
            "boot_id": "a",
            "seq": 1,
            "source_id": "payment-probe",
            "observed_at": self.stamp(0),
            "ready_endpoints": 2,
            "probe_result": "success",
            "latency_ms": 1,
        }
        self.assertEqual(self.client.post("/api/v1/payment-samples", json=payment).status_code, 200)
        # Remove only the new empty extension to recreate the previous DB shape.
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("DROP TABLE path_events; DROP TABLE path_samples; DROP TABLE tcp_paths;")
        self.restart()
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["status"], "UP")
        self.send(0)
        self.send(5)
        self.send(10)
        self.send(15, 250)
        self.send(20, 250)
        self.now += timedelta(days=7, seconds=1)
        self.restart()
        self.assertEqual(self.state()["events"], [])
        self.assertEqual(self.history(), [])
        self.assertEqual(self.send(0), "expired")
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("path_samples", "path_events", "tcp_paths"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0], 1)

    def test_inconsistent_latency_never_enters_window_or_votes(self):
        self.send(0, 300)
        self.send(5, 320)
        self.now = self.base + timedelta(seconds=10)
        for result, latency in (("success", None), ("timeout", 3), ("error", 3), ("unknown", 3)):
            response = self.post(self.sample(10, latency, result=result))
            self.assertEqual(response.status_code, 422)
        self.send(15, 340)
        state = self.state()
        self.assertEqual(state["events"], [])
        self.assertEqual(len(self.history()), 3)
        path = state["paths"][0]
        self.assertEqual((path["attempt_count"], path["timeout_count"], path["p95_ms"]), (3, 0, 340))
        self.send(20, 325)
        self.send(25, 315)
        self.assertEqual(self.state()["events"][0]["opened_at"], self.stamp(25))

    def test_invalid_combinations_and_query_times(self):
        body = self.sample(0)
        for kwargs in (
            {"latency_ms": None},
            {"port": 0},
            {"latency_ms": -1},
            {"result": "timeout"},
            {"observed_at": self.stamp(10)},
            {"source_pod_uid": ""},
        ):
            self.assertEqual(self.post(dict(body, **kwargs)).status_code, 422, kwargs)
        self.assertEqual(
            self.client.get(
                "/api/v1/path-history", params={"start": self.stamp(1), "end": self.stamp(0)}
            ).status_code,
            422,
        )
        self.assertFalse(self.state()["paths"])

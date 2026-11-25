"""Service summary regressions with synthetic measurements and a real temporary SQLite database."""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import SCHEMA, create_app


class ServiceSummaryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "collector.sqlite"
        self.start = datetime(2026, 11, 26, tzinfo=timezone.utc)
        self.now = self.start

    def start_collector(self):
        self.client = self.enterContext(TestClient(create_app(self.path, clock=lambda: self.now)))

    def send(self, service, seq, *, result="success", ready=1, boot="new", **extra):
        payment = service == "paymentservice"
        url = "/api/v1/payment-samples" if payment else "/api/v1/service-samples"
        body = {
            "agent_id": "probe",
            "boot_id": boot,
            "seq": seq,
            "source_id": "payment-probe",
            "observed_at": utc_text(self.now),
            "ready_endpoints": ready,
            "probe_result": result,
            "latency_ms": 2.0 if result == "success" else None,
        }
        if not payment:
            body["service_id"] = service
        return self.client.post(url, json=dict(body, **extra))

    def service(self, name):
        response = self.client.get("/api/v1/services/summary")
        response.raise_for_status()
        return next(s for s in response.json()["services"] if s["service_id"] == name)

    def test_upgrade_preserves_old_payment_ids_and_open_event(self):
        before = self.start - timedelta(seconds=10)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            for i, sample_id in enumerate((32, 40, 51)):
                at = before + timedelta(seconds=5 * i)
                db.execute(
                    """INSERT INTO samples VALUES (?,'probe','old',?,'payment-probe',?,?,0,'error',4,?,1)""",
                    (sample_id, i, utc_text(at), utc_text(at), int(at.timestamp()) // 5),
                )
            db.execute(
                """INSERT INTO events VALUES ('original-event','CRITICAL','payment-down-v1','기존 사건',
                           ?,NULL,32,51,51,NULL)""",
                (utc_text(self.start),),
            )
        self.start_collector()
        row = self.service("paymentservice")
        self.assertEqual(
            (row["event_id"], row["rule_version"], row["status"], row["sample"]["sample_id"]),
            ("original-event", "payment-down-v1", "DOWN", 51),
        )
        self.assertEqual(
            self.send("paymentservice", 2, boot="old", result="error", ready=0, latency_ms=4).json(),
            {"result": "duplicate"},
        )
        self.assertEqual(self.send("frontend", 2, boot="old").status_code, 409)
        self.send("frontend", 3).raise_for_status()
        new = self.service("frontend")["sample"]
        self.assertGreater(new["sample_id"], 51)
        self.assertEqual(self.client.get(f"/api/v1/services/frontend/samples/{new['sample_id']}").json(), new)
        self.assertEqual(self.client.get("/api/v1/services/frontend/samples/51").status_code, 404)
        for seq in (4, 5):
            self.now += timedelta(seconds=5)
            self.send("paymentservice", seq).raise_for_status()
        paid = self.client.get("/api/v1/payment-state").json()
        self.assertEqual(
            (paid["status"], len(paid["events"]), paid["events"][0]["event_id"]), ("UP", 1, "original-event")
        )
        self.assertEqual(paid["events"][0]["recovered_at"], utc_text(self.now))
        self.assertTrue(self.client.get("/api/v1/services/paymentservice/samples/32").is_success)

    def test_new_validation_retry_race_and_legacy_payload(self):
        self.start_collector()
        for result, latency in (("success", None), ("error", 0), ("timeout", 3), ("unknown", 1)):
            response = self.send("frontend", 4, result=result, latency_ms=latency)
            self.assertEqual(response.status_code, 422, response.text)
        self.assertIsNone(self.service("frontend")["sample"])
        self.assertEqual(self.service("frontend")["attempt_count"], 0)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.send("frontend", 4).json()["result"], range(4)))
        self.assertCountEqual(results, ["evaluated", "duplicate", "duplicate", "duplicate"])
        self.assertEqual(self.send("paymentservice", 4).status_code, 409)
        self.send("paymentservice", 5, result="error", latency_ms=2).raise_for_status()
        self.assertEqual(self.service("paymentservice")["p95_ms"], None)

    def test_boot_streak_and_retired_sender(self):
        self.start_collector()

        def bad(seq, boot):
            return self.send("cartservice", seq, boot=boot, ready=0, result="timeout").json()["result"]

        for i, boot in enumerate(("a", "a", "b", "b", "b")):
            self.now = self.start + timedelta(seconds=i * 5)
            self.assertEqual(bad(i, boot), "evaluated")
            self.assertEqual(self.service("cartservice")["status"], "DOWN" if i == 4 else "UNKNOWN")
        event = self.service("cartservice")["event_id"]
        self.now += timedelta(seconds=5)
        self.assertEqual(self.send("cartservice", 8, boot="a").json()["result"], "stored")
        self.assertEqual(self.send("cartservice", 1, boot="b").json()["result"], "stored")
        self.assertEqual(self.service("cartservice")["sample"]["seq"], 4)
        self.send("cartservice", 9, boot="b").raise_for_status()
        self.assertEqual(self.service("cartservice")["event_id"], event)
        self.now += timedelta(seconds=5)
        self.send("cartservice", 10, boot="b").raise_for_status()
        self.assertEqual(self.service("cartservice")["status"], "UP")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT event_id,recovered_at FROM service_events").fetchall(),
                [(event, utc_text(self.now))],
            )

    def test_warn_evidence_matches_cpu_and_path_state_and_history(self):
        self.start_collector()
        for seq in range(3):
            self.now = self.start + timedelta(seconds=5 * seq)
            at = utc_text(self.now)
            self.send("frontend", seq * 10).raise_for_status()
            self.send("checkoutservice", seq * 10 + 1).raise_for_status()
            path = {
                "agent_id": "path-agent",
                "boot_id": "boot",
                "seq": seq,
                "source_id": "checkoutservice",
                "destination_id": "paymentservice",
                "port": 50051,
                "method": "tcp_connect",
                "source_pod_uid": "checkout-pod",
                "observed_at": at,
                "result": "success",
                "latency_ms": 301,
            }
            self.client.post("/api/v1/path-samples", json=path).raise_for_status()
            message = {
                "node_id": "worker",
                "agent_id": "node-agent",
                "boot_id": "boot",
                "seq": seq * 2,
                "observed_at": at,
            }
            self.client.post("/api/v1/heartbeats", json=message).raise_for_status()
            container = {
                "namespace": "boutique",
                "service_id": "frontend",
                "pod_name": "frontend-a",
                "pod_uid": "cpu-pod",
                "container_name": "server",
                "container_started_at": utc_text(self.start - timedelta(hours=1)),
                "cpu_observed_at": at,
                "cpu_cores": 0.18,
                "cpu_limit_cores": 0.2,
            }
            self.client.post(
                "/api/v1/resource-snapshots",
                json=dict(message, seq=seq * 2 + 1, resources=[], container_cpu=[container]),
            ).raise_for_status()
        for svc, kind in (("frontend", "cpu"), ("checkoutservice", "path")):
            row = self.service(svc)
            self.assertEqual(row["status"], "WARN")
            (proof,) = row["warnings"]
            self.assertEqual(proof["kind"], kind)
            state = self.client.get(f"/api/v1/{kind}-state").json()
            (event,) = state["events"]
            self.assertEqual(
                (proof["event_id"], proof["rule_version"]), (event["event_id"], event["rule_version"])
            )
            (latest,) = state["containers" if kind == "cpu" else "paths"]
            self.assertEqual(proof["sample_id"], latest["sample_id"])
            raw = self.client.get(f"/api/v1/{kind}-history").json()["samples"]
            witness = next(s for s in raw if s["sample_id"] == proof["sample_id"])
            identity = "pod_uid" if kind == "cpu" else "source_pod_uid"
            self.assertEqual(proof[identity], witness[identity])
        self.assertEqual(self.service("paymentservice")["status"], "UNKNOWN")
        self.now += timedelta(seconds=15)
        self.send("frontend", 80).raise_for_status()
        self.send("checkoutservice", 81).raise_for_status()
        for svc in ("frontend", "checkoutservice"):
            row = self.service(svc)
            self.assertEqual((row["status"], row["warnings"]), ("UP", []))

    def test_restart_prunes_expired_nine_service_rows_without_reusing_ids(self):
        with TestClient(create_app(self.path, clock=lambda: self.now)) as self.client:
            self.send("adservice", 1).raise_for_status()
            expired = self.service("adservice")["sample"]["sample_id"]
        self.now += timedelta(days=7, seconds=1)
        self.start_collector()
        self.assertIsNone(self.service("adservice")["sample"])
        self.assertEqual(self.client.get(f"/api/v1/services/adservice/samples/{expired}").status_code, 404)
        self.assertEqual(self.send("adservice", 1, observed_at=utc_text(self.start)).json(), {"result": "expired"})
        self.send("emailservice", 2).raise_for_status()
        self.assertGreater(self.service("emailservice")["sample"]["sample_id"], expired)

    def test_nearest_rank_successes_and_all_timeouts(self):
        self.start_collector()
        for i in range(20):
            self.send("adservice", i * 2, latency_ms=i + 1).raise_for_status()
            self.send("cartservice", i * 2 + 1, ready=0, result="timeout").raise_for_status()
            self.now += timedelta(seconds=5)
        good = self.service("adservice")
        bad = self.service("cartservice")
        self.assertEqual((good["p95_ms"], good["attempt_count"], good["error_rate"]), (19, 20, 0))
        self.assertEqual((bad["p95_ms"], bad["timeout_count"], bad["error_rate"]), (None, 20, 1))

    def test_failed_path_warning_and_service_down_are_independent(self):
        self.start_collector()
        for seq in range(3):
            self.now = self.start + timedelta(seconds=5 * seq)
            self.send("checkoutservice", seq * 2).raise_for_status()
            self.send("paymentservice", seq * 2 + 1, ready=0, result="error").raise_for_status()
            self.client.post(
                "/api/v1/path-samples",
                json={
                    "agent_id": "path-probe",
                    "boot_id": "b",
                    "seq": seq,
                    "source_id": "checkoutservice",
                    "destination_id": "paymentservice",
                    "source_pod_uid": "pod-a",
                    "port": 50051,
                    "method": "tcp_connect",
                    "observed_at": utc_text(self.now),
                    "result": "timeout",
                    "latency_ms": None,
                },
            ).raise_for_status()
        checkout = self.service("checkoutservice")
        payment = self.service("paymentservice")
        self.assertEqual((checkout["status"], payment["status"]), ("WARN", "DOWN"))
        (warning,) = checkout["warnings"]
        self.assertEqual(payment["warnings"], [warning])
        self.assertEqual((warning["status"], warning["rule_version"]), ("FAILED", "path-failure-v1"))
        self.assertNotEqual(warning["event_id"], payment["event_id"])
        self.now += timedelta(seconds=15)
        stale = self.service("paymentservice")
        self.assertEqual(
            (stale["status"], stale["event_id"], stale["warnings"]), ("UNKNOWN", payment["event_id"], [])
        )

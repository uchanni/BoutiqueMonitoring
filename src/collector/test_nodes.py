import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import create_app
from src.collector.resources import SCHEMA as RESOURCE_SCHEMA


class NodeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "collector.db"
        self.now = datetime(2026, 11, 25, tzinfo=timezone.utc)
        self.client = None
        self.addCleanup(lambda: self.client and self.client.__exit__(None, None, None))

    def start(self):
        if self.client:
            self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.path, clock=lambda: self.now))
        self.client.__enter__()

    def send(self, seq, *, node="worker-b", boot="1", age=0, pods=None):
        payload = {
            "agent_id": node,
            "node_id": node,
            "seq": seq,
            "boot_id": boot,
            "observed_at": utc_text(self.now - timedelta(seconds=age)),
        }
        route = "heartbeats"
        if pods is not None:
            route = "resource-snapshots"
            payload["resources"] = [
                {
                    "scope": "pod",
                    "namespace": "boutique",
                    "service_id": "paymentservice",
                    "pod_uid": uid,
                    "pod_name": "pay-" + uid,
                    "cpu_cores": None,
                    "memory_bytes": None,
                    "rx_bytes": None,
                    "tx_bytes": None,
                    "rx_bytes_per_second": None,
                    "tx_bytes_per_second": None,
                }
                for uid in pods
            ]
        response = self.client.post("/api/v1/" + route, json=payload)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def state(self):
        response = self.client.get("/api/v1/node-state")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def history(self, **params):
        response = self.client.get("/api/v1/node-history", params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["heartbeats"]

    def test_placement_frozen_evidence_links_recovery_and_restart(self):
        self.start()
        start = utc_text(self.now)
        self.send(1, age=2)
        self.send(2, pods=["prior"])
        self.now += timedelta(seconds=5)
        self.send(3, pods=["pay-a", "pay-b"])
        self.send(1, node="worker-a", pods=["other-worker"])
        self.send(4, pods=["late"], age=1)
        self.now += timedelta(seconds=14, microseconds=999999)
        self.assertEqual(self.state()["events"], [])
        self.now += timedelta(microseconds=1)
        (opened,) = self.state()["events"]
        self.assertEqual(opened["opening_heartbeat"]["received_at"], start)
        self.assertEqual(opened["opening_sample_ids"], [self.history(node_id="worker-b")[0]["sample_id"]])
        self.assertTrue(opened["placement_known"])
        self.assertEqual(opened["placement_snapshot"]["seq"], 3)
        self.assertEqual([r["pod_uid"] for r in opened["affected_services"]], ["pay-a", "pay-b"])
        self.send(1, boot="2", pods=["replacement"])
        self.send(2, boot="2")
        self.assertEqual(self.send(2, boot="2"), "duplicate")
        self.now += timedelta(seconds=1)
        self.assertEqual(self.send(9, boot="1"), "stored")
        self.assertEqual(self.send(3, boot="2", age=20), "stored")
        self.start()
        self.assertEqual(self.state()["events"], [opened])
        self.now += timedelta(seconds=4)
        self.send(4, boot="2")
        (closed,) = self.state()["events"]
        self.assertEqual(closed["event_id"], opened["event_id"])
        self.assertEqual(closed["placement_snapshot"], opened["placement_snapshot"])
        self.assertEqual(closed["affected_services"], opened["affected_services"])
        self.assertEqual(closed["recovered_at"], utc_text(self.now))
        self.assertTrue(closed["recovery_evidence_complete"])
        self.assertEqual([r["seq"] for r in closed["recovery_heartbeats"]], [2, 4])
        history = {r["sample_id"]: r for r in self.history(node_id="worker-b")}
        self.assertEqual([history[i] for i in closed["recovery_sample_ids"]], closed["recovery_heartbeats"])
        self.assertEqual(history[closed["opening_sample_ids"][0]], closed["opening_heartbeat"])
        self.assertEqual(
            {(r["boot_id"], r["seq"]) for r in history.values() if not r["accepted"]}, {("1", 9), ("2", 3)}
        )
        self.assertEqual(self.history(start=start, end=start), [])
        self.assertEqual(self.history(node_id="worker-a"), [])
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["events"], [])

    def test_missing_snapshot_vs_known_empty_and_expired_first_recovery(self):
        self.start()
        self.send(1)
        self.send(1, node="worker-a")
        self.send(2, node="worker-a", pods=[])
        self.now += timedelta(seconds=20)
        events = {e["node_id"]: e for e in self.state()["events"]}
        self.assertFalse(events["worker-b"]["placement_known"])
        self.assertTrue(events["worker-a"]["placement_known"])
        self.assertEqual(events["worker-a"]["affected_services"], [])
        self.assertIsNone(events["worker-b"]["placement_observed_at"])
        self.send(2)
        self.now += timedelta(seconds=20)
        self.send(3)
        self.assertIsNone(next(e for e in self.state()["events"] if e["node_id"] == "worker-b")["recovered_at"])
        self.now += timedelta(seconds=5)
        self.send(4)
        event = next(e for e in self.state()["events"] if e["node_id"] == "worker-b")
        self.assertEqual([r["seq"] for r in event["recovery_heartbeats"]], [3, 4])

    def test_old_db_unverified_history_and_unfrozen_events(self):
        # Minimal old DB with a partially recovered worker. The first recovery receipt's
        # vote and original placement were never recorded alongside that event.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(RESOURCE_SCHEMA)
            last = utc_text(self.now)
            opened = utc_text(self.now - timedelta(seconds=5))
            expired = utc_text(self.now - timedelta(seconds=25))
            db.execute(
                """INSERT INTO resource_messages(agent_id,boot_id,seq,kind,node_id,observed_at,received_at,digest)
                          VALUES ('worker-b','1',1,'heartbeat','worker-b',?,?,X'00')""",
                (last, last),
            )
            db.execute(
                """INSERT INTO resource_nodes(node_id,agent_id,boot_id,newest_observed,hb_seq,hb_observed,
                          last_heartbeat_at,status,recovery_count) VALUES ('worker-b','worker-b','1',?,1,?,?,'SUSPECTED',1)""",
                (last, last, last),
            )
            db.execute("INSERT INTO resource_boots VALUES ('worker-b','worker-b','1')")
            db.execute(
                """INSERT INTO heartbeat_events(event_id,node_id,opened_at,last_heartbeat_at)
                          VALUES ('old-id','worker-b',?,?)""",
                (opened, expired),
            )
        self.start()
        self.send(2, pods=["new-location"])
        (e,) = self.state()["events"]
        self.assertFalse(e["placement_known"])
        self.assertIsNone(e["opening_heartbeat"])
        (old,) = self.history()
        self.assertIsNone(old["accepted"])
        self.now += timedelta(seconds=5)
        self.send(3)
        self.start()
        (e,) = self.state()["events"]
        self.assertEqual(e["event_id"], "old-id")
        self.assertEqual(e["recovered_at"], utc_text(self.now))
        self.assertFalse(e["placement_known"])
        self.assertFalse(e["recovery_evidence_complete"])
        self.assertEqual([r["seq"] for r in e["recovery_heartbeats"]], [3])
        self.assertEqual(self.history()[0], old)

    def test_evidence_outlives_raw_opening_without_reusing_heartbeat_ids(self):
        self.start()
        self.send(1)
        self.send(2, pods=["original"])
        self.now += timedelta(seconds=20)
        opening = self.state()["events"][0]
        self.now += timedelta(days=7)
        self.start()
        self.assertEqual(self.history(), [])
        self.send(1, boot="2")
        self.now += timedelta(seconds=5)
        self.send(2, boot="2")
        event = self.state()["events"][0]
        self.assertEqual(event["opening_heartbeat"], opening["opening_heartbeat"])
        self.assertEqual(event["affected_services"], opening["affected_services"])
        self.assertLess(event["opening_sample_ids"][0], min(event["recovery_sample_ids"]))

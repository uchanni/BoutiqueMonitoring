"""CPU incident lifecycle under authoritative Pod inventory updates."""

import sqlite3
import unittest
from contextlib import closing
from datetime import timedelta

from src.collector import test_cpu


class ReplacementTests(unittest.TestCase):
    def setUp(self):
        self.t = test_cpu.CpuApiTests()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.t.restart()
        for sec in (0, 5, 10):
            self.t.send(sec, self.t.row(sec))
        (self.event,) = self.t.events()
        self.new = {
            "pod_uid": "replacement",
            "pod_name": "frontend-new",
            "service_id": "frontend",
            "node_id": "other",
            "container_names": ["server"],
            "created_at": self.t.stamp(12),
            "phase": "Running",
            "terminating": False,
        }

    def report(self, sec, pods, stamp=None, node="node", heartbeat=True, boot="a"):
        t = self.t
        t.now = max(t.now, t.base + timedelta(seconds=sec))
        hdr = {"agent_id": node, "node_id": node, "boot_id": boot, "observed_at": t.stamp(sec)}
        if heartbeat:
            t.client.post("/api/v1/heartbeats", json=dict(hdr, seq=2 * sec + 100)).raise_for_status()
        inv = {
            "namespace": "boutique",
            "resource_version": f"v{sec}",
            "observed_at": t.stamp(sec if stamp is None else stamp),
            "pods": pods,
        }
        body = dict(hdr, seq=2 * sec + 101, resources=[], pod_inventory=inv)
        reply = t.client.post("/api/v1/resource-snapshots", json=body)
        reply.raise_for_status()
        return reply.json(), body

    def test_evidence_and_history_after_migration_and_restart(self):
        t = self.t
        # Existing E1 event predates the inventory tables, and its UID is already gone.
        with closing(sqlite3.connect(t.path)) as db:
            db.executescript("DROP TABLE cpu_inventory_clock; DROP TABLE cpu_replacements;")
        t.restart()
        self.report(15, [self.new], node="other", heartbeat=False)
        self.assertIsNone(t.events()[0]["recovered_at"])
        reply, body = self.report(20, [self.new], node="other")
        self.assertEqual(reply["result"], "evaluated")
        self.assertEqual(t.client.post("/api/v1/resource-snapshots", json=body).json()["result"], "duplicate")
        self.assertEqual(
            t.client.post("/api/v1/resource-snapshots", json={**body, "pod_inventory": None}).status_code, 409
        )
        t.restart()
        (item,) = t.events()
        self.assertEqual(
            (item["event_id"], item["closure_reason"], item["recovered_at"]),
            (self.event["event_id"], "pod_replaced", t.stamp(20)),
        )
        self.assertEqual(item["replacement_pod_uid"], "replacement")
        self.assertEqual(item["recovery_sample_ids"], [])
        proof = item["closure_evidence"]
        self.assertEqual(
            (proof["resource_version"], proof["replacement_node_id"], proof["seq"]), ("v20", "other", 141)
        )
        self.assertEqual(t.state()["containers"], [])
        feed = t.client.get("/api/v1/incidents?kind=cpu").json()
        self.assertEqual(feed["open_count"], 0)
        self.assertIn("Pod 교체로 종료", feed["recent_recovered"][0]["recovery"]["summary"])
        history = t.client.get(
            "/api/v1/cpu-history", params={"service_id": "frontend", "start": t.stamp(20)}
        ).json()
        self.assertEqual(history["replacements"][0]["closure_evidence"], proof)
        self.assertEqual(
            t.client.get("/api/v1/cpu-history", params={"end": t.stamp(20)}).json()["replacements"], []
        )
        for sec in (25, 30, 35):
            t.send(sec, t.row(sec))
        self.assertEqual(len(t.events()), 1)

    def test_inventory_ambiguity_lateness_and_sender_disconnect(self):
        t = self.t
        for sec, pods in [
            (15, [self.new, self.new | {"pod_uid": "uid", "terminating": True}]),
            (20, []),
            (25, [self.new | {"created_at": t.stamp(-50)}]),
            (30, [self.new | {"created_at": None}]),
            (35, [self.new | {"phase": "Pending"}]),
            (40, [self.new | {"terminating": True}]),
            (45, [self.new, self.new | {"pod_uid": "second"}]),
        ]:
            self.report(sec, pods)
            self.assertIsNone(t.events()[0]["recovered_at"])
        self.report(50, [self.new], stamp=44, node="other")
        self.report(55, [self.new], stamp=20)
        self.report(80, [self.new], heartbeat=False)
        self.assertIsNone(t.events()[0]["recovered_at"])
        self.report(85, [self.new])
        self.assertIsNone(t.events()[0]["recovered_at"])
        self.report(90, [self.new])
        self.assertEqual(t.events()[0]["closure_reason"], "pod_replaced")

    def test_standard_cpu_recovery(self):
        t = self.t
        for sec in (15, 20):
            t.send(sec, t.row(sec, 0.02))
        (item,) = t.events()
        self.assertEqual(item["closure_reason"], "cpu_recovered")
        self.assertIsNone(item["replacement_pod_uid"])
        self.assertEqual(len(item["recovery_sample_ids"]), 2)

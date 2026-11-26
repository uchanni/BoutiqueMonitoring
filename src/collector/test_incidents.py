"""Incident API tests with historical exports and isolated synthetic timing cases."""

import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import create_app

ARCHIVE = Path(__file__).resolve().parents[2] / "evidence" / "experiments"


def read(name):
    return json.loads((ARCHIVE / name).read_bytes())


def insert(db, table, values):
    # An API export also contains derived fields. Restore only columns in the table.
    fields = [r[1] for r in db.execute(f"PRAGMA table_info({table})") if r[1] in values]
    data = [json.dumps(values[k]) if isinstance(values[k], (dict, list)) else values[k] for k in fields]
    return db.execute(f"INSERT INTO {table}({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})", data)


class IncidentFeedTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "collector.db"
        self.now = datetime(2026, 11, 26, tzinfo=timezone.utc)
        self.client = self.enterContext(TestClient(create_app(self.db_path, clock=lambda: self.now)))

    def feed(self, kind=None):
        response = self.client.get("/api/v1/incidents", params={"kind": kind} if kind else {})
        response.raise_for_status()
        return response.json()

    def test_exported_e1_e2_e3_e4_e5_incidents_and_witnesses(self):
        # Import saved event IDs, timestamps and observations from the live experiments.
        # Surrogate message/path keys below are local to this temporary database.
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            for line in (ARCHIVE / "e2-payment-live-02/collector/samples.jsonl").read_text().splitlines():
                insert(db, "samples", json.loads(line))
            (pay,) = read("e2-payment-live-02/collector/events.json")
            insert(db, "events", pay)

            (cpu,) = read("e1-live-01/final-state.json")["events"]
            for raw in read("e1-live-01/cpu-history.json")["samples"]:
                if raw["sample_id"] in cpu["opening_sample_ids"] + cpu["recovery_sample_ids"]:
                    msg = insert(db, "resource_messages", {**raw, "kind": "snapshot", "digest": b"fixture"})
                    insert(db, "cpu_samples", {**raw, "message_id": msg.lastrowid})
            insert(db, "cpu_events", cpu)

            path_id = None
            path_events = []
            for run, rule in (("e3-live-01", "path-latency-v1"), ("e4-live-01", "path-failure-v1")):
                (event,) = (e for e in read(run + "/final-state.json")["events"] if e["rule_version"] == rule)
                if path_id is None:
                    path_id = insert(db, "tcp_paths", event).lastrowid
                insert(db, "path_events", {**event, "path_id": path_id})
                for row in read(run + "/history.json")["samples"]:
                    if row["sample_id"] in event["opening_sample_ids"] + event["recovery_sample_ids"]:
                        slot = int(datetime.fromisoformat(row["observed_at"]).timestamp() // 5)
                        insert(db, "path_samples", {**row, "path_id": path_id, "slot": slot})
                path_events.append(event)

            (node,) = read("e5-live-01/recovered-cluster.json")["node_state"]["events"]
            insert(db, "heartbeat_events", node)
            insert(
                db,
                "heartbeat_event_evidence",
                {
                    "event_id": node["event_id"],
                    "placement": node["placement_snapshot"],
                    "affected": node["affected_services"],
                    "opening_heartbeat": node["opening_heartbeat"],
                    "recovery_heartbeats": node["recovery_heartbeats"],
                },
            )

        feed = self.feed()
        self.assertEqual((feed["open_count"], feed["recovered_count"]), (0, 5))
        items = {e["event_id"]: e for e in feed["recent_recovered"]}
        for original in [cpu, pay, *path_events, node]:
            item = items[original["event_id"]]
            for field in ("rule_version", "severity", "opened_at", "recovered_at"):
                self.assertEqual(item[field], original[field])
            if original is not pay:
                for stage in ("opening", "recovery"):
                    self.assertEqual(item[stage]["sample_ids"], original[stage + "_sample_ids"])
                    self.assertNotIn("결측", item[stage]["summary"])
        payment = items[pay["event_id"]]
        self.assertEqual(payment["opening"]["sample_ids"], [122, 123, 124])
        self.assertEqual(payment["recovery"]["sample_ids"], [128, 129])
        self.assertIn("Ready 0 /", payment["opening"]["summary"])
        self.assertIn("99.537%", items[cpu["event_id"]]["opening"]["summary"])
        self.assertIn("0.1%", items[cpu["event_id"]]["recovery"]["summary"])
        latency, failure = [items[e["event_id"]] for e in path_events]
        self.assertIn("350.535 ms", latency["opening"]["summary"])
        self.assertIn("0.256 ms", latency["recovery"]["summary"])
        self.assertIn("timeout, timeout, timeout", failure["opening"]["summary"])
        self.assertIn("0.248 ms", failure["recovery"]["summary"])
        self.assertEqual(failure["target"], "checkoutservice → paymentservice:50051 (TCP)")
        worker = items[node["event_id"]]
        self.assertEqual(worker["service_ids"], ["paymentservice"])
        self.assertIn("Suspected", worker["opening"]["summary"])
        self.assertIn("20.969초", worker["opening"]["summary"])
        self.assertIn(node["recovery_heartbeats"][-1]["received_at"], worker["recovery"]["summary"])

    def test_filter_before_counts_cap_and_sort_and_missing_legacy_evidence(self):
        def node(db, name, opened, recovered):
            insert(
                db,
                "heartbeat_events",
                {
                    "event_id": name,
                    "node_id": name,
                    "opened_at": utc_text(opened),
                    "recovered_at": utc_text(recovered) if recovered else None,
                    "last_heartbeat_at": utc_text(opened - timedelta(seconds=20)),
                },
            )

        with closing(sqlite3.connect(self.db_path)) as db, db:
            cutoff = self.now - timedelta(days=7)
            for i in range(13):
                node(db, f"node-{i}", self.now - timedelta(days=1), self.now - timedelta(seconds=i))
            node(db, "open-old", cutoff - timedelta(days=10), None)
            node(db, "open-new", self.now, None)
            # Include rows on both sides of the read cutoff before the next maintenance pass.
            for name, when in (
                ("pay-boundary", cutoff),
                ("pay-expired", cutoff - timedelta(microseconds=1)),
                ("pay-future", self.now + timedelta(microseconds=1)),
            ):
                insert(
                    db,
                    "events",
                    {
                        "event_id": name,
                        "severity": "CRITICAL",
                        "rule_version": "payment-down-v1",
                        "reason": "test",
                        "opened_at": utc_text(when - timedelta(seconds=30)),
                        "recovered_at": utc_text(when),
                        "first_bad_sample": 20,
                        "opening_sample": 22,
                        "last_bad_sample": 22,
                        "recovery_sample": None,
                    },
                )
        all_events = self.feed()
        self.assertEqual([e["event_id"] for e in all_events["open"]], ["open-new", "open-old"])
        self.assertEqual(all_events["open_count"], 2)
        first = all_events["open"][0]
        self.assertEqual(
            (first["recovery"], first["service_ids"], first["opening"]["sample_ids"]), (None, [], [])
        )
        self.assertIn("배치 기록 결측", first["opening"]["summary"])
        self.assertEqual(all_events["recovered_count"], 14)
        self.assertEqual(
            [e["event_id"] for e in all_events["recent_recovered"]], [f"node-{i}" for i in range(10)]
        )
        filtered = self.feed("availability")
        self.assertEqual((filtered["open_count"], filtered["recovered_count"]), (0, 1))
        (pay,) = filtered["recent_recovered"]
        self.assertEqual(pay["event_id"], "pay-boundary")
        self.assertEqual(pay["opening"]["sample_ids"], [20, 22])
        self.assertIn("원자료 결측", pay["opening"]["summary"])
        self.assertEqual(pay["recovery"]["sample_ids"], [])
        self.assertIn("0/2", pay["recovery"]["summary"])
        self.assertEqual(self.client.get("/api/v1/incidents?kind=typo").status_code, 422)

    def test_nonpayment_http_incident_keeps_id_with_interleaved_samples(self):
        self.assertEqual(
            self.feed(),
            {
                "generated_at": utc_text(self.now),
                "open_count": 0,
                "recovered_count": 0,
                "open": [],
                "recent_recovered": [],
            },
        )
        for i, outcome in enumerate(("error", "timeout", "error", "success", "success")):
            self.now += timedelta(seconds=5)
            body = {
                "agent_id": "test",
                "boot_id": "a",
                "seq": 2 * i,
                "source_id": "payment-probe",
                "observed_at": utc_text(self.now),
                "service_id": "frontend",
                "probe_result": outcome,
                "ready_endpoints": int(outcome == "success"),
                "latency_ms": 1 if outcome == "success" else None,
            }
            self.client.post("/api/v1/service-samples", json=body).raise_for_status()
            self.client.post(
                "/api/v1/service-samples",
                json={
                    **body,
                    "service_id": "cartservice",
                    "seq": 2 * i + 1,
                    "ready_endpoints": 1,
                    "probe_result": "success",
                    "latency_ms": 2,
                },
            ).raise_for_status()
            if i == 2:
                (opened,) = self.feed("availability")["open"]
                self.assertIsNone(opened["recovery"])
        feed = self.feed("availability")
        (recovered,) = feed["recent_recovered"]
        self.assertEqual(feed["open"], [])
        self.assertEqual(recovered["event_id"], opened["event_id"])
        self.assertEqual(recovered["service_ids"], ["frontend"])
        self.assertIn("HTTP", recovered["opening"]["summary"])
        self.assertEqual(recovered["opening"]["sample_ids"], [1, 3, 5])
        self.assertEqual(recovered["recovery"]["sample_ids"], [7, 9])
        with closing(sqlite3.connect(self.db_path)) as db, db:
            db.execute("DELETE FROM service_samples WHERE id=3")
        (partial,) = self.feed()["recent_recovered"]
        self.assertEqual(partial["opening"]["sample_ids"], [1, 5])
        self.assertIn("2/3", partial["opening"]["summary"])

    def test_open_has_no_cap_and_pruned_cpu_path_samples_keep_stored_ids(self):
        opened = utc_text(self.now - timedelta(days=8))
        with closing(sqlite3.connect(self.db_path)) as db, db:
            for i in range(11):
                insert(
                    db,
                    "heartbeat_events",
                    {
                        "event_id": f"hb-{i}",
                        "node_id": f"n{i}",
                        "opened_at": opened,
                        "last_heartbeat_at": utc_text(self.now - timedelta(days=8, seconds=20)),
                    },
                )
            (cpu,) = read("e1-live-01/final-state.json")["events"]
            insert(db, "cpu_events", {**cpu, "recovered_at": None, "recovery_sample_ids": []})
            (path,) = read("e3-live-01/final-state.json")["events"]
            path_id = insert(db, "tcp_paths", path).lastrowid
            insert(
                db, "path_events", {**path, "path_id": path_id, "recovered_at": None, "recovery_sample_ids": []}
            )
        feed = self.feed()
        self.assertEqual((feed["open_count"], len(feed["open"]), feed["recovered_count"]), (13, 13, 0))
        for kind, source in (("cpu", cpu), ("path", path)):
            (event,) = self.feed(kind)["open"]
            self.assertEqual(event["opening"]["sample_ids"], source["opening_sample_ids"])
            self.assertIn("0/3", event["opening"]["summary"])
            self.assertIn("결측", event["opening"]["summary"])
            self.assertIsNone(event["recovery"])

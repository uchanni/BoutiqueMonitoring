"""Independent resource API acceptance with an isolated clock, DB and HTTP requests."""
import tempfile
import sqlite3
import time
import unittest
import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from src.agent import node_agent
from src.collector.main import create_app

BASE = datetime(2026, 11, 24, tzinfo=timezone.utc)
API = "/api/v1/"
SNAP = "resource-snapshots"
HB = "heartbeats"


def stamp(offset):
    return (BASE + timedelta(seconds=offset)).isoformat()


def message(seq, second, *, node="node-a", boot="boot-1"):
    return dict(agent_id=node, node_id=node, boot_id=boot, seq=seq, observed_at=stamp(second))


def row(uid=None):
    return dict(scope="pod" if uid else "node", namespace="boutique" if uid else None,
                service_id="paymentservice" if uid else None, pod_name="payment-1" if uid else None,
                pod_uid=uid, cpu_cores=0.125, memory_bytes=524288, rx_bytes=20000, tx_bytes=10000,
                rx_bytes_per_second=None, tx_bytes_per_second=None)


class Contract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "isolated.sqlite3"
        self.second = 0
        self.start_client()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))

    def start_client(self):
        self.client = TestClient(create_app(db_path=self.db,
                                            clock=lambda: BASE + timedelta(seconds=self.second)))
        self.client.__enter__()

    def post(self, path, payload, *, conflict=False):
        response = self.client.post(API + path, json=payload)
        if conflict:
            self.assertEqual(response.status_code, 409, response.text)
        else:
            self.assertTrue(response.is_success, response.text)

    def read(self, path, **params):
        response = self.client.get(API + path, params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait_for_db_value(self, sql, expected):
        with closing(sqlite3.connect(self.db)) as db:
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                actual = db.execute(sql).fetchone()[0]
                if actual == expected:
                    return
                time.sleep(0.1)
        self.fail(f"timer did not set {expected!r}: {sql}, observed {actual!r}")

    def snapshot(self, seq, second, *rows, node="node-a"):
        return dict(message(seq, second, node=node), resources=list(rows))

    def test_uid_history_boundaries_missing_and_late(self):
        original = self.snapshot(1, 0, row(), row("uid-old"))
        self.post(SNAP, original)
        self.post(SNAP, original)
        self.post(SNAP, dict(original, resources=[row()]), conflict=True)
        self.second = 10
        partial = dict(row("uid-new"), cpu_cores=None, rx_bytes_per_second=None,
                       tx_bytes_per_second=0.0)
        self.post(SNAP, self.snapshot(3, 10, row(), partial))
        self.post(SNAP, self.snapshot(2, 5, row(), row("uid-old")))
        self.post(SNAP, self.snapshot(1, 0, row(), row("uid-other"), node="node-b"))
        latest = self.read("resources/latest")["resources"]
        self.assertEqual({r["pod_uid"] for r in latest if r["scope"] == "pod"}, {"uid-new", "uid-other"})
        observed = next(r for r in latest if r["pod_uid"] == "uid-new")
        for f, expected in partial.items():
            self.assertEqual(observed[f], expected, f)
        rows = self.read("resources/history", node_id="node-a", service_id="paymentservice",
                         pod_uid="uid-old", start=stamp(0), end=stamp(10))["resources"]
        self.assertEqual([datetime.fromisoformat(r["observed_at"].replace("Z", "+00:00"))
                          for r in rows], [BASE, BASE+timedelta(seconds=5)])
        self.assertEqual([r["pod_uid"] for r in rows], ["uid-old", "uid-old"])
        self.assertFalse(self.read("resources/history", node_id="node-b", pod_uid="uid-old")["resources"])
        self.assertFalse(self.read("resources/history", pod_uid="uid-new", end=stamp(10))["resources"])

    def test_heartbeat_expiry_restart_duplicate_and_old_boot(self):
        def status():
            return next(n["status"] for n in self.read("resources/latest")["nodes"] if n["node_id"]=="node-a")
        for self.second in (0, 5):
            self.post(HB, message(self.second+1, self.second))
        self.assertEqual(status(), "HEALTHY")
        self.second = 25
        self.wait_for_db_value("SELECT count(*) FROM heartbeat_events WHERE recovered_at IS NULL", 1)
        self.assertEqual(status(), "SUSPECTED")
        self.post(HB, message(6, 5))
        self.post(HB, message(7, 4))
        self.assertEqual(status(), "SUSPECTED")
        self.second = 26
        fresh = message(1, 26, boot="boot-2")
        self.post(HB, fresh)
        self.post(HB, fresh)
        self.assertEqual(status(), "SUSPECTED")
        self.second = 27
        self.post(HB, message(8, 27))
        self.assertEqual(status(), "SUSPECTED")
        self.second = 31
        self.post(HB, message(2, 31, boot="boot-2"))
        self.assertEqual(status(), "HEALTHY")
        self.wait_for_db_value("SELECT count(*) FROM heartbeat_events WHERE recovered_at IS NOT NULL", 1)
        self.post(SNAP, dict(message(3, 31, boot="boot-2"), resources=[row(), row("uid-live")]))
        before = self.read("resources/latest")
        self.client.__exit__(None, None, None)
        self.start_client()
        self.assertEqual(before, self.read("resources/latest"))
        self.assertEqual(len(self.read("resources/history", pod_uid="uid-live")["resources"]), 1)

    def test_shared_key_collision(self):
        self.post(HB, message(1, 0))
        self.post(SNAP, self.snapshot(1, 0, row()), conflict=True)
        self.assertFalse(self.read("resources/history")["resources"])

    def test_retention_and_payment_compatibility(self):
        self.post(SNAP, self.snapshot(1, 0, row()))
        self.second = 7*86400+1
        self.post(SNAP, self.snapshot(2, self.second, row()))
        self.assertEqual(len(self.read("resources/history", node_id="node-a")["resources"]), 1)
        self.wait_for_db_value("SELECT count(*) FROM resource_rows", 1)
        payment = dict(agent_id="p", boot_id="p1", seq=1, source_id="payment-probe",
                       observed_at=stamp(self.second), ready_endpoints=1, probe_result="success", latency_ms=0.5)
        self.post("payment-samples", payment)
        self.assertEqual(self.read("payment-state")["status"], "UP")
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/resources").status_code, 200)


class Agent(unittest.TestCase):
    def test_rates_use_source_time_uid_reset_and_missing(self):
        previous = {}

        def measure(t, rx, tx, uid="first", age_ns=0, expected_status="measured"):
            nonlocal previous
            stats = dict(podRef=dict(uid=uid, namespace="boutique"), cpu={"usageNanoCores": 250000000},
                         startTime=stamp(-100), network=dict(name="eth0", time=stamp(t), rxBytes=rx, txBytes=tx))
            pods = [dict(metadata=dict(uid=uid, name="same-name", namespace="boutique",
                                       labels={"app": "frontend"}), spec={"nodeName": "n"})]
            clock_ns = (int(BASE.timestamp()) + t) * 10**9 + age_ns
            body, _, previous = node_agent.snapshot_records(
                "n", {"node": {"nodeName": "n"}, "pods": [stats]}, pods, previous, now_ns=clock_ns)
            pod = next(r for r in body["resources"] if r["scope"] == "pod")
            self.assertEqual(pod["network_rate_status"], expected_status)
            if expected_status == "unavailable":
                self.assertIsNone(pod["network_interval_end"])
                self.assertIsNone(pod["network_interval_start"])
            if expected_status == "reused":
                self.assertEqual(pod["network_interval_start"], stamp(0).replace("+00:00", "Z"))
                self.assertEqual(pod["network_interval_end"], stamp(2).replace("+00:00", "Z"))
            self.assertEqual((pod["cpu_cores"], pod["memory_bytes"]), (0.25, None))
            return pod["rx_bytes_per_second"], pod["tx_bytes_per_second"]

        self.assertEqual(measure(0, 100, 300, expected_status="unavailable"), (None, None))
        self.assertEqual(measure(2, 180, 340), (40, 20))
        self.assertEqual(measure(2, 180, 340, age_ns=10**9, expected_status="reused"), (40, 20))
        self.assertEqual(measure(7, 10, 390), (None, 10))
        self.assertEqual(measure(12, 110, None), (20, None))
        self.assertEqual(measure(17, 150, 800, uid="second", expected_status="unavailable"), (None, None))

        previous = {}
        measure(0, 100, 300, expected_status="unavailable")
        measure(2, 180, 340)
        self.assertEqual(measure(2, 180, 340, age_ns=20 * 10**9, expected_status="reused"), (40, 20))
        self.assertEqual(measure(2, 180, 340, age_ns=20 * 10**9 + 1,
                                 expected_status="unavailable"), (None, None))

    def test_failed_summary_still_sends_heartbeat(self):
        async def check():
            summary_failed = asyncio.Event()
            loop = asyncio.get_running_loop()

            def fail(*_args):
                loop.call_soon_threadsafe(summary_failed.set)
                raise OSError("synthetic Summary failure")

            publish = AsyncMock()
            with patch.object(node_agent, "read_summary", side_effect=fail), \
                 patch.object(node_agent, "read_pods", return_value=[]), \
                 patch.object(node_agent, "publish", publish):
                task = asyncio.create_task(node_agent.run("n", "127.0.0.1", 0))
                try:
                    await asyncio.wait_for(summary_failed.wait(), timeout=2)
                    await asyncio.sleep(0.05)
                    self.assertEqual([call.args[0] for call in publish.await_args_list], ["heartbeats"])
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()

import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import create_app


class ResourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "collector.db"
        self.now = datetime(2026, 11, 24, 10, tzinfo=timezone.utc)
        self.client = None
        self.restart()
        self.addCleanup(lambda: self.client.__exit__(None, None, None))

    def restart(self):
        if self.client:
            self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.path, clock=lambda: self.now))
        self.client.__enter__()

    def message(self, seq, *, boot="a", node="worker", age=0):
        return dict(agent_id=node, node_id=node, boot_id=boot, seq=seq,
                    observed_at=utc_text(self.now - timedelta(seconds=age)))

    def resource(self, uid=None, **changes):
        row = dict(scope="node", namespace=None, service_id=None, pod_uid=None, pod_name=None,
                   cpu_cores=0.25, memory_bytes=1024, rx_bytes=125, tx_bytes=80,
                   rx_bytes_per_second=None, tx_bytes_per_second=None)
        if uid:
            row.update(scope="pod", namespace="boutique", service_id="cartservice",
                       pod_uid=uid, pod_name="cart")
        return dict(row, **changes)

    def post(self, message, expected=200):
        path = "resource-snapshots" if "resources" in message else "heartbeats"
        r = self.client.post("/api/v1/" + path, json=message)
        self.assertEqual(r.status_code, expected, r.text)
        return r.json()

    def latest(self):
        return self.client.get("/api/v1/resources/latest").json()

    def history(self, **filters):
        r = self.client.get("/api/v1/resources/history", params=filters)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["resources"]

    def test_per_node_latest_and_ordered_history_with_half_open_filters(self):
        first = utc_text(self.now)
        self.post(dict(self.message(1), resources=[self.resource(), self.resource("old")]))
        self.post(dict(self.message(1, node="node-b"), resources=[self.resource("other")]))
        self.now += timedelta(seconds=10)
        end = utc_text(self.now)
        self.post(dict(self.message(3), resources=[self.resource("new", cpu_cores=None)]))
        self.post(dict(self.message(2, age=5), resources=[self.resource("old", rx_bytes_per_second=2.5)]))
        self.restart()
        state = self.latest()
        self.assertEqual({r["pod_uid"] for r in state["resources"]}, {"new","other"})
        self.assertTrue(all(r["status"] == "UNKNOWN" for r in state["nodes"]))
        filtered = self.history(node_id="worker", pod_uid="old", service_id="cartservice", start=first,end=end)
        self.assertEqual([r["rx_bytes_per_second"] for r in filtered], [None,2.5])
        self.assertEqual([r["observed_at"] for r in filtered], sorted(r["observed_at"] for r in filtered))
        self.assertEqual(self.history(start=end,end=end), [])
        self.assertEqual([r["pod_uid"] for r in self.history(start=end)], ["new"])
        self.assertEqual(self.history(pod_uid="other",node_id="worker"), [])

    def test_concurrent_retry_and_conflict_across_message_types(self):
        body = dict(self.message(1), resources=[self.resource("uid")])
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(self.post, [body]*4))
        self.assertCountEqual([r["result"] for r in replies],["evaluated"] + ["duplicate"]*3)
        self.post(dict(body, resources=[]),409)
        self.post(self.message(1),409)
        self.assertEqual(len(self.history()),1)
        self.assertEqual(self.latest()["nodes"][0]["status"], "UNKNOWN")
        self.assertIsNone(self.latest()["nodes"][0]["last_heartbeat_at"])

    def test_idle_expiry_recovery_across_restart_and_old_boot_replay(self):
        first = self.message(10, age=3)
        self.post(first)
        last_received = utc_text(self.now)
        self.now += timedelta(seconds=19,milliseconds=999)
        self.assertEqual(self.latest()["nodes"][0],dict(node_id="worker",status="HEALTHY",
                                                       last_heartbeat_at=last_received))
        self.now += timedelta(milliseconds=1)
        # Wait for the central timer, without any HTTP traffic, and read its durable transition.
        until = time.monotonic()+4
        with closing(sqlite3.connect(self.path)) as db:
            while db.execute("SELECT COUNT(*) FROM heartbeat_events").fetchone()[0]==0:
                self.assertLess(time.monotonic(),until)
                time.sleep(0.05)
        self.post(first)
        self.post(self.message(11,age=20))
        self.assertEqual(self.latest()["nodes"][0]["last_heartbeat_at"],last_received)
        self.post(self.message(1,boot="b"))
        self.assertEqual(self.latest()["nodes"][0]["status"],"SUSPECTED")
        self.restart()
        self.now += timedelta(seconds=5)
        self.post(self.message(12,boot="a"))
        self.post(self.message(2,boot="b",age=5))  # same observed time
        self.assertEqual(self.latest()["nodes"][0]["status"],"SUSPECTED")
        self.post(self.message(3,boot="b"))
        self.assertEqual(self.latest()["nodes"][0]["status"],"HEALTHY")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT severity,recovered_at FROM heartbeat_events").fetchall(),
                             [("WARNING",utc_text(self.now))])
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["events"],[])

    def test_new_boot_snapshot_retires_older_agent_and_recovery_count_can_expire(self):
        self.post(self.message(1))
        self.post(dict(self.message(2), resources=[self.resource("old")]))
        self.now += timedelta(seconds=20)
        self.post(self.message(3))
        self.assertEqual(self.latest()["nodes"][0]["status"], "SUSPECTED")
        self.now += timedelta(seconds=20)
        self.post(self.message(4))
        self.assertEqual(self.latest()["nodes"][0]["status"], "SUSPECTED")
        self.now += timedelta(seconds=1)
        self.post(dict(self.message(1, boot="b"),resources=[self.resource("new")]))
        self.now += timedelta(seconds=1)
        self.post(dict(self.message(5),resources=[self.resource("late")]))
        self.post(self.message(6))
        self.post(self.message(2,boot="b"))
        self.assertEqual(self.latest()["nodes"][0]["status"], "SUSPECTED")
        self.now += timedelta(seconds=5)
        self.post(self.message(3,boot="b"))
        self.assertEqual(self.latest()["nodes"][0]["status"], "HEALTHY")
        self.assertEqual([r["pod_uid"] for r in self.latest()["resources"]], ["new"])
        self.assertEqual(len(self.history(pod_uid="late")),1)

    def test_retention_physical_deletion_and_boundary(self):
        old = dict(self.message(1),resources=[self.resource()])
        self.post(old)
        self.post(self.message(2))
        self.now += timedelta(days=7)
        self.restart()
        self.assertEqual(len(self.history()),1)
        self.now += timedelta(microseconds=1)
        self.restart()
        self.assertEqual(self.history(),[])
        self.assertEqual(self.latest()["resources"],[])
        self.assertEqual(self.post(old)["result"], "expired")
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("resource_messages","resource_rows"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)

    def test_invalid_types_and_query_times_and_static_page(self):
        m = self.message(1)
        for row in (self.resource(cpu_cores=-1),self.resource("p",pod_uid=None),
                    self.resource(memory_bytes=True),self.resource(namespace="bad")):
            self.post(dict(m,resources=[row]),422)
        self.post(dict(m,resources=[self.resource(),self.resource()]),422)
        self.post(dict(m,observed_at="2026-11-24T10:00:00"),422)
        self.post(self.message(2, age=-10),422)
        url="/api/v1/resources/history"
        self.assertEqual(self.client.get(url, params=dict(start="2026-11-24T10:00:00")).status_code,422)
        self.assertEqual(self.client.get(url, params=dict(start="2026-11-24T10:00:00Z",
                                                          end="2026-11-23T10:00:00Z")).status_code,422)
        page = self.path.parent / "resources.html"
        with patch("src.collector.resources.RESOURCE_DASHBOARD", page):
            self.assertEqual(self.client.get("/resources").status_code,404)
            page.write_text("<title>Resources</title>")
            self.assertEqual(self.client.get("/resources").text,page.read_text())

    def test_network_intervals_round_trip_per_row_and_digest(self):
        start = "2026-11-24T09:59:55.000000001Z"
        end = "2026-11-24T09:59:59.999999999Z"
        node = self.resource(network_interval_start=start, network_interval_end=end,
                             network_rate_status="measured", rx_bytes_per_second=0)
        pod = self.resource("missing", network_rate_status="unavailable")
        legacy = self.resource("legacy", tx_bytes_per_second=4)
        first = dict(self.message(11), resources=[node,pod,legacy])
        self.post(first)
        self.restart()
        self.assertEqual(self.post(first)["result"], "duplicate")
        changed = node | {"network_interval_start":"2026-11-24T09:59:55.000000002Z"}
        self.post(first | {"resources":[changed,pod,legacy]},409)
        self.now += timedelta(seconds=5)
        self.post(dict(self.message(12), resources=[node | {"network_rate_status":"reused"}]))
        row, = self.latest()["resources"]
        self.assertEqual((row["network_interval_start"],row["network_interval_end"],row["network_rate_status"],
                          row["rx_bytes_per_second"],row["tx_bytes_per_second"]), (start,end,"reused",0,None))
        history = self.history()
        self.assertEqual([r["network_rate_status"] for r in history],["measured","unavailable",None,"reused"])
        self.assertIsNone(history[2]["network_interval_end"])
        self.assertEqual(history[2]["tx_bytes_per_second"],4)

    def test_reuse_age_and_native_interval_validation(self):
        end = "2026-11-24T09:59:40.000000Z"
        row = self.resource(network_interval_start="2026-11-24T09:59:35Z", network_interval_end=end,
                            network_rate_status="reused", tx_bytes_per_second=7)
        body = self.message(12)
        for changes in (
            {"network_interval_end":"2026-11-24T09:59:39.999999999Z"},
            {"network_interval_end":"2026-11-24T10:00:00.000000001Z"},
            {"network_interval_start":end}, {"network_interval_start":None},
            {"network_interval_end":"2026-11-24T10:59:40+01:00"},
            {"tx_bytes_per_second":None}, {"network_rate_status":"unavailable"},
            {"network_rate_status":None}, {"network_rate_status":"bad"},
        ):
            with self.subTest(changes=changes):
                self.post(dict(body,resources=[row | changes]),422)
        self.post(dict(body,resources=[row]))
        self.assertEqual(self.latest()["resources"][0]["network_rate_status"],"reused")

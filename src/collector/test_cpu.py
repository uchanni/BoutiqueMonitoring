import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from src.collector.common import native_utc, utc_text
from src.collector.main import create_app
from src.collector.resources import SCHEMA as PRE_CPU_SCHEMA


class CpuApiTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "collector.db"
        self.base = datetime(2026, 11, 25, tzinfo=timezone.utc)
        self.now = self.base
        self.client = None
        self.addCleanup(lambda: self.client and self.client.__exit__(None, None, None))

    def restart(self):
        if self.client:
            self.client.__exit__(None, None, None)
        self.client = TestClient(create_app(self.path, clock=lambda: self.now))
        self.client.__enter__()

    def stamp(self, second):
        return utc_text(self.base + timedelta(seconds=second))

    def msg(self, sec, **changes):
        return dict(dict(agent_id="node", boot_id="a", seq=sec + 50, node_id="node",
                         observed_at=self.stamp(sec), resources=[]), **changes)

    def row(self, sec, cores=.16, **changes):
        return dict(dict(namespace="boutique", service_id="frontend", pod_uid="uid", pod_name="frontend-1",
                         container_name="server", container_started_at=self.stamp(-100),
                         cpu_observed_at=self.stamp(sec), cpu_cores=cores, cpu_limit_cores=.2), **changes)

    def send(self, sec, *rows, **changes):
        self.now = max(self.now, self.base + timedelta(seconds=sec))
        response = self.client.post("/api/v1/resource-snapshots", json=self.msg(sec, container_cpu=rows, **changes))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["result"]

    def state(self):
        response = self.client.get("/api/v1/cpu-state")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def events(self):
        return self.state()["events"]

    def history(self, **params):
        response = self.client.get("/api/v1/cpu-history",params=params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["samples"]

    def test_boundary_native_cache_restart_controls_and_recovery_evidence(self):
        self.restart()
        def report(poll, native, cores):
            rows = [self.row(native, cores), self.row(native, .01, service_id="paymentservice",pod_uid="control")]
            return self.send(poll,*rows)
        report(0,0,.16)
        self.assertEqual(report(0,0,.16),"duplicate")
        report(5,0,.16)  # next snapshot contains the same kubelet sample
        report(10,10,.16)
        self.assertEqual(self.events(),[])
        self.restart()
        report(15,15,.16)
        opened = self.events()[0]
        self.assertEqual(opened["severity"],"WARNING")
        self.assertEqual(opened["opened_at"],self.stamp(15))
        self.assertIsNone(opened["recovered_at"])
        self.assertEqual([r["status"] for r in self.state()["containers"]],["WARN","NORMAL"])
        report(20,20,.1399)
        report(25,25,.14)  # exactly 70% interrupts recovery
        report(30,30,.1399)
        report(35,30,.1399)
        self.restart()
        self.assertIsNone(self.events()[0]["recovered_at"])
        report(40,40,.1399)
        closed = self.events()[0]
        self.assertEqual(closed["event_id"],opened["event_id"])
        self.assertEqual(closed["recovered_at"],self.stamp(40))
        self.assertEqual(closed["last_observed_at"],native_utc(self.stamp(40)))
        all_rows = self.history(service_id="frontend")
        by_id = {r["sample_id"]:r for r in all_rows}
        self.assertEqual([by_id[i]["cpu_observed_at"] for i in closed["opening_sample_ids"]],
                         [native_utc(self.stamp(x)) for x in (0,10,15)])
        self.assertEqual([by_id[i]["cpu_observed_at"] for i in closed["recovery_sample_ids"]],
                         [native_utc(self.stamp(x)) for x in (30,40)])
        self.assertEqual([r["voted"] for r in all_rows[:3]],[1,0,1])
        self.assertEqual(len(self.history(service_id="frontend",start=self.stamp(10),end=self.stamp(20))),2)
        self.assertEqual(self.state()["containers"][0]["status"],"NORMAL")
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["events"],[])

    def test_missing_inputs_and_skipped_snapshot_interrupt(self):
        self.restart()
        for offset,invalid in enumerate([dict(cpu_limit_cores=None),dict(cpu_limit_cores=0),
                                          dict(cpu_cores=None),dict(cpu_observed_at=None),
                                          dict(container_started_at=None)]):
            at = 15*offset
            self.send(at,self.row(at))
            self.send(at+5,self.row(at+5))
            self.send(at+10,self.row(at+10,**invalid))
            state = self.state()["containers"][0]
            self.assertEqual(state["status"],"UNKNOWN")
            if invalid.get("cpu_limit_cores",1) in (0,None):
                self.assertIsNone(state["utilization_pct"])
                self.assertEqual(state["cpu_cores"],.16)
        self.send(75,self.row(75))
        self.send(80,self.row(80))
        self.send(85)
        self.assertEqual(self.state()["containers"],[])
        self.send(90,self.row(90))
        self.send(100,self.row(100))
        self.send(105,self.row(105))
        self.assertEqual(self.events(),[])
        self.send(110,self.row(110))
        self.assertEqual(self.events()[0]["opened_at"],self.stamp(110))

    def test_boot_instance_and_uid_do_not_bridge_or_recover_old_instance(self):
        self.restart()
        self.send(0,self.row(0))
        self.send(5,self.row(5))
        self.send(10,self.row(10),boot_id="b",seq=1)
        self.send(15,self.row(15, container_started_at=self.stamp(12)),boot_id="b",seq=3)
        self.send(20,self.row(20, container_started_at=self.stamp(12)),boot_id="b",seq=5)
        self.assertEqual(self.events(),[])
        self.send(25,self.row(25, container_started_at=self.stamp(12)),boot_id="b",seq=7)
        event = self.events()[0]
        self.send(30,self.row(30,.01,container_started_at=self.stamp(28)),boot_id="b",seq=9)
        self.send(35,self.row(35,.01,container_started_at=self.stamp(28)),boot_id="b",seq=11)
        self.send(40,self.row(40,.01,pod_uid="new-pod"),boot_id="b",seq=13)
        self.assertEqual(self.events(),[event])
        self.assertEqual(self.state()["containers"][0]["pod_uid"],"new-pod")
        self.send(41,self.row(41),boot_id="a")
        self.assertEqual(self.history()[-1]["voted"],0)
        self.assertEqual(self.state()["containers"][0]["pod_uid"],"new-pod")

    def test_late_observations_stale_nodes_and_null_limit_do_not_vote(self):
        self.restart()
        self.client.post("/api/v1/heartbeats",json={k:v for k,v in self.msg(0,seq=0).items() if k!="resources"})
        self.send(0,self.row(0))
        self.send(5,self.row(5))
        self.send(3,self.row(3))
        self.assertEqual(self.history()[1]["voted"],0)
        self.now += timedelta(seconds=20)
        self.assertEqual(self.state()["containers"][0]["status"],"UNKNOWN")
        for at in (25,30,35):
            self.send(at,self.row(at))
            self.assertEqual(self.state()["containers"][0]["status"],"UNKNOWN")
        self.assertEqual(self.events(),[])
        self.assertEqual(self.history()[-1]["voted"],0)
        # Fresh envelope with an expired or future native observation on another node.
        for at,native in [(40,10),(45,60)]:
            self.send(at,self.row(native),node_id="other",agent_id="other")
            self.assertEqual(self.history()[-1]["voted"],0)

    def test_distinct_native_nanoseconds_and_clock_anomaly(self):
        self.restart()
        self.send(0,self.row(0,container_started_at=self.stamp(1000)))
        for at, tail in [(5,"123456781"),(10,"123456782"),(15,"123456783")]:
            native = "2026-11-25T00:00:04." + tail + "Z"
            self.send(at,self.row(at,cpu_observed_at=native))
        self.assertEqual(len(self.events()),1)
        self.assertEqual(self.history()[-1]["cpu_observed_at"],"2026-11-25T00:00:04.123456783Z")
        changed = self.row(15,cpu_observed_at="2026-11-25T00:00:04.123456784Z")
        self.assertEqual(self.client.post("/api/v1/resource-snapshots",
                                         json=self.msg(15,container_cpu=[changed])).status_code,409)

    def test_six_digit_live_cpu_db_can_retry_and_close_its_open_event(self):
        self.restart()
        start = "2026-11-24T23:59:00.123456Z"
        for t in (0, 5, 10):
            self.send(t,self.row(t,container_started_at=start))
        event_id = self.events()[0]["event_id"]
        # Seed the exact digest produced by the old datetime-based CPU extension.
        # It encoded whole seconds without a fraction and truncated others to six digits.
        wire = self.msg(10,container_cpu=[self.row(10,container_started_at=start)])
        wire["observed_at"] = "2026-11-25T00:00:10Z"
        wire["container_cpu"][0]["cpu_observed_at"] = "2026-11-25T00:00:10Z"
        digest = hashlib.sha256(json.dumps(wire,separators=(",",":")).encode()).digest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE resource_messages SET digest=? WHERE seq=60",(digest,))
            db.execute("UPDATE cpu_tracks SET instance_start=?,watermark=?",(start, self.stamp(10)))
            db.execute("UPDATE cpu_events SET container_started_at=?,last_observed_at=?",(start,self.stamp(10)))
            db.execute("UPDATE cpu_samples SET container_started_at=?",(start,))
        self.restart()
        for instance in (start, start.replace("456Z","456000Z")):
            row = self.row(10,container_started_at=instance,cpu_observed_at="2026-11-25T00:00:10.000000000Z")
            self.assertEqual(self.send(10,row),"duplicate")
        self.assertEqual(len(self.history()),3)
        # First new low sample carries a nonzero nanosecond extension to the old watermark.
        self.send(15,self.row(15,.1,container_started_at=start.replace("456Z","456000Z"),
                              cpu_observed_at="2026-11-25T00:00:10.000000001Z"))
        self.send(20,self.row(20,.1,container_started_at=start))
        e = self.events()
        self.assertEqual(len(e),1)
        self.assertEqual((e[0]["event_id"],e[0]["recovered_at"]),(event_id,self.stamp(20)))
        self.assertEqual(len(e[0]["recovery_sample_ids"]),2)
        self.assertEqual(self.state()["containers"][0]["status"],"NORMAL")

    def test_pre_e1_db_upgrade_and_retransmission(self):
        # Frozen old wire representation, independent of today's Pydantic model.
        old_node = dict(scope="node",namespace=None,service_id=None,pod_uid=None,pod_name=None,
                        cpu_cores=.1,memory_bytes=100,rx_bytes=20,tx_bytes=30,
                        rx_bytes_per_second=None,tx_bytes_per_second=None)
        payload = self.msg(0,resources=[old_node],observed_at="2026-11-25T00:00:00Z")
        digest = hashlib.sha256(json.dumps(payload,separators=(",",":")).encode()).digest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(PRE_CPU_SCHEMA)
            db.execute("""INSERT INTO resource_messages(id,agent_id,boot_id,seq,kind,node_id,observed_at,received_at,digest)
                          VALUES (1,'node','a',50,'snapshot','node',?,?,?)""",(self.stamp(0),self.stamp(0),digest))
            db.execute("INSERT INTO resource_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",(1,*old_node.values()))
            db.execute("INSERT INTO resource_nodes(node_id,latest_snapshot) VALUES ('node',1)")
        self.restart()
        for old in (payload,dict(payload,container_cpu=[])):
            self.assertEqual(self.client.post("/api/v1/resource-snapshots",json=old).json(),{"result":"duplicate"})
        self.assertEqual(self.client.post("/api/v1/resource-snapshots",
                                         json=dict(payload,container_cpu=[self.row(0)])).status_code,409)
        self.assertEqual(len(self.client.get("/api/v1/resources/history").json()["resources"]),1)
        self.assertEqual(self.state(),{"containers":[],"events":[]})
        self.send(5,self.row(5))
        self.restart()
        self.assertEqual(len(self.history()),1)

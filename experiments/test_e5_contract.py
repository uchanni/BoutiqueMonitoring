"""E5 API acceptance on a temporary SQLite database and an injected UTC clock."""
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from src.collector.main import create_app


class NodeContract(unittest.TestCase):
    def test_isolated_worker_outage_and_recovery(self):
        start = datetime(2026, 11, 25, 0, tzinfo=timezone.utc)
        now = start
        target = "test-worker-b"
        controls = ("test-server", "test-worker-a")
        with tempfile.TemporaryDirectory() as temp, TestClient(
            create_app(Path(temp)/"collector.db", clock=lambda: now)
        ) as client:
            def send(node, seq, boot="first", *, observed=None, pods=None):
                msg = dict(node_id=node, agent_id=node, boot_id=boot, seq=seq,
                           observed_at=(now if observed is None else observed).isoformat())
                route = "heartbeats"
                if pods is not None:
                    route = "resource-snapshots"
                    msg["resources"] = [
                        dict(scope="pod", namespace="boutique", service_id="paymentservice",
                             pod_uid=uid, pod_name="pay-"+uid, cpu_cores=None, memory_bytes=None,
                             rx_bytes=None, tx_bytes=None, rx_bytes_per_second=None, tx_bytes_per_second=None)
                        for uid in pods
                    ]
                reply = client.post("/api/v1/"+route, json=msg)
                self.assertEqual(reply.status_code, 200, reply.text)
                return reply.json()["result"]

            def state():
                reply = client.get("/api/v1/node-state")
                self.assertEqual(reply.status_code, 200, reply.text)
                data = reply.json()
                return {n["node_id"]:n["status"] for n in data["nodes"]}, data["events"]

            for node in (target,*controls):
                send(node,1)
            send(target,2,pods=["original"])
            for seq in range(2,6):
                now = start + timedelta(seconds=(seq-1)*5)
                for node in controls:
                    send(node,seq)
            deadline = time.monotonic()+4
            while True:
                nodes, events = state()
                if nodes[target]=="SUSPECTED" or time.monotonic()>=deadline:
                    break
                time.sleep(.1)
            self.assertEqual(nodes, {target:"SUSPECTED", **dict.fromkeys(controls,"HEALTHY")})
            incident, = events
            self.assertEqual((incident["node_id"],incident["severity"]),(target,"WARNING"))
            self.assertIsNone(incident["recovered_at"])
            self.assertEqual({p["pod_uid"] for p in incident["affected_services"]},{"original"})
            now += timedelta(seconds=1)
            send(target,1,"new",pods=["replacement"])
            self.assertEqual(send(target,2,"new"),"evaluated")
            self.assertEqual(send(target,2,"new"),"duplicate")
            now += timedelta(seconds=1)
            send(target,3,"first")
            send(target,4,"new",observed=start)
            self.assertEqual(state()[0][target],"SUSPECTED")
            now += timedelta(seconds=4)
            send(target,5,"new")
            nodes, events = state()
            closed, = events
            self.assertEqual(nodes[target],"HEALTHY")
            self.assertEqual(closed["event_id"],incident["event_id"])
            self.assertEqual(closed["affected_services"],incident["affected_services"])
            self.assertEqual([(r["boot_id"],r["seq"]) for r in closed["recovery_heartbeats"]],[("new",2),("new",5)])
            self.assertEqual(datetime.fromisoformat(closed["recovered_at"].replace("Z","+00:00")), now)
            history = client.get("/api/v1/node-history", params={
                "node_id":target,"start":start.isoformat(),"end":(now+timedelta(seconds=1)).isoformat()
            })
            self.assertEqual(history.status_code,200,history.text)
            rows = history.json()["heartbeats"]
            self.assertTrue(rows and all(r["node_id"]==target for r in rows))
            keys = [(r["boot_id"],r["seq"]) for r in rows]
            self.assertEqual(len(keys),len(set(keys)))
            self.assertIn(("new",5),keys)
            self.assertNotIn(("new",1),keys)  # snapshot
            index = {r["sample_id"]:r for r in rows}
            self.assertTrue(all(index[i]["accepted"] for i in closed["recovery_sample_ids"]))
            self.assertEqual({(r["boot_id"],r["seq"]) for r in rows if r["accepted"] is False},
                             {("first",3),("new",4)})


if __name__=="__main__":
    unittest.main()

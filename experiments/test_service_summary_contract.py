"""Independent availability checks using the public API and a temporary SQLite DB."""
import asyncio
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from src.agent import service_agent
from src.collector.main import create_app


# Expected ClusterIP service ports in the pinned Online Boutique manifest.
PORTS = {
    "adservice": 9555, "cartservice": 7070, "checkoutservice": 5050,
    "currencyservice": 7000, "emailservice": 5000, "frontend": 80,
    "paymentservice": 50051, "productcatalogservice": 3550,
    "recommendationservice": 8080, "shippingservice": 50051,
}
PUBLIC_SAMPLE = {"sample_id","agent_id","boot_id","seq","observed_at","received_at",
                 "ready_endpoints","probe_result","latency_ms"}


class SummaryContract(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.now = datetime(2026,11,26,tzinfo=timezone.utc)
        self.client = self.enterContext(TestClient(create_app(Path(temp.name)/"test.db",clock=lambda:self.now)))

    def post(self, service, seq, ready=1, result="success", *, age=0, source="payment-probe", latency=2):
        sample = dict(agent_id="test-agent",boot_id="boot",seq=seq,source_id=source,
                      observed_at=(self.now-timedelta(seconds=age)).isoformat(),ready_endpoints=ready,
                      probe_result=result,latency_ms=latency if result=="success" else None)
        if service == "paymentservice":
            return self.client.post("/api/v1/payment-samples",json=sample)
        return self.client.post("/api/v1/service-samples",json=dict(service_id=service,**sample))

    def view(self):
        reply = self.client.get("/api/v1/services/summary")
        self.assertEqual(reply.status_code,200,reply.text)
        data = reply.json()
        rows = {r["service_id"]:r for r in data["services"]}
        self.assertEqual(len(data["services"]),10)
        self.assertEqual(set(rows),set(PORTS))
        counts = {s:sum(row["status"]==s for row in rows.values()) for s in ("UP","DOWN","WARN","UNKNOWN")}
        self.assertEqual(counts,data["counts"])
        for name,r in rows.items():
            self.assertEqual((r["method"],r["port"],r["source_id"]),
                             ("http" if name=="frontend" else "tcp",PORTS[name],"payment-probe"))
            self.assertTrue(r["reason"])
            if r["sample"] is not None:
                self.assertTrue(PUBLIC_SAMPLE.issubset(r["sample"]))
        return rows

    def test_initial_unknown_catalog_and_exact_freshness_boundary(self):
        self.assertTrue(all(r["status"]=="UNKNOWN" and r["sample"] is None for r in self.view().values()))
        for seq,name in enumerate(PORTS):
            self.assertEqual(self.post(name,seq).status_code,200)
        good = self.view()
        self.assertTrue(all(r["status"]=="UP" for r in good.values()))
        self.now += timedelta(seconds=14,milliseconds=999)
        self.assertTrue(all(r["status"]=="UP" for r in self.view().values()))
        self.now += timedelta(milliseconds=1)
        self.assertTrue(all(r["status"]=="UNKNOWN" for r in self.view().values()))
        self.assertEqual(self.post("frontend",100,ready=None,result="success").status_code,200)
        self.assertEqual(self.view()["frontend"]["status"],"UNKNOWN")

    def test_agent_batches_roundtrip_through_both_collector_routes(self):
        sent = []
        async def check(name):
            return "success",float(PORTS[name])/1000
        def deliver(sample,url):
            route = urlsplit(url).path
            reply = self.client.post(route,json=sample)
            reply.raise_for_status()
            sent.append((route,sample))
            return True
        with patch.object(service_agent,"read_ready_counts",return_value=dict.fromkeys(PORTS,1)), \
             patch.object(service_agent,"check",check), \
             patch.object(service_agent.payment_agent,"publish",deliver), redirect_stdout(io.StringIO()):
            for slot in (1,2):
                asyncio.run(service_agent.run_tick("roundtrip","one-boot","payment-probe",slot,self.now.isoformat()))
                self.now += timedelta(seconds=5)
        self.assertEqual(len(sent),20)
        self.assertEqual(len({sample["seq"] for _,sample in sent}),20)
        for route,sample in sent:
            name = sample.get("service_id","paymentservice")
            expected = "/api/v1/payment-samples" if name=="paymentservice" else "/api/v1/service-samples"
            self.assertEqual(route,expected)
        rows = self.view()
        self.assertTrue(all(r["status"]=="UP" and r["attempt_count"]==2 for r in rows.values()))
        self.assertEqual({r["sample"]["seq"] for r in rows.values()},{s["seq"] for _,s in sent[10:]})

    def test_retries_and_other_services_do_not_extend_failure_streak(self):
        self.post("frontend",1,0,"timeout").raise_for_status()
        self.assertEqual(self.post("frontend",1,0,"timeout").json()["result"],"duplicate")
        self.assertEqual(self.post("frontend",1,0,"error").status_code,409)
        self.post("frontend",2,0,"error").raise_for_status()  # same five-second slot
        self.post("shippingservice",3,0,"error").raise_for_status()
        self.now += timedelta(seconds=5)
        self.post("frontend",4,0,"timeout").raise_for_status()
        self.assertNotEqual(self.view()["frontend"]["status"],"DOWN")
        self.now += timedelta(seconds=5)
        self.post("frontend",5,0,"error").raise_for_status()
        self.assertEqual(self.view()["frontend"]["status"],"DOWN")
        self.assertNotEqual(self.view()["shippingservice"]["status"],"DOWN")
        self.now += timedelta(seconds=5)
        self.post("frontend",6).raise_for_status()
        self.assertEqual(self.view()["frontend"]["status"],"DOWN")
        self.now += timedelta(seconds=5)
        self.post("frontend",7).raise_for_status()
        self.assertEqual(self.view()["frontend"]["status"],"UP")

    def test_gap_ambiguous_or_foreign_source_cannot_open_incident(self):
        self.post("cartservice",1,0,"timeout").raise_for_status()
        self.now += timedelta(seconds=10)
        self.post("cartservice",2,0,"error").raise_for_status()
        self.now += timedelta(seconds=5)
        self.post("cartservice",3,ready=None,result="timeout").raise_for_status()
        self.assertEqual(self.view()["cartservice"]["status"],"UNKNOWN")
        for seq in range(4,7):
            self.now += timedelta(seconds=5)
            self.post("cartservice",seq,0,"error",source="other-source")
        self.assertNotEqual(self.view()["cartservice"]["status"],"DOWN")
        self.assertEqual(self.post("redis-cart",99).status_code,422)

    def test_cross_service_key_collision_and_legacy_payment_source(self):
        self.post("paymentservice",1).raise_for_status()
        self.assertEqual(self.post("cartservice",1).status_code,409)
        self.post("frontend",2).raise_for_status()
        self.assertEqual(self.post("paymentservice",2).status_code,409)
        for seq in range(3,6):
            self.now += timedelta(seconds=5)
            self.post("paymentservice",seq,0,"error").raise_for_status()
        row = self.view()["paymentservice"]
        legacy = self.client.get("/api/v1/payment-state").json()
        self.assertEqual(row["status"],legacy["status"])
        self.assertEqual(row["status"],"DOWN")
        self.assertEqual(len(legacy["events"]),1)
        self.assertEqual(row["event_id"],legacy["events"][0]["event_id"])
        for seq in (6,7):
            self.now += timedelta(seconds=5)
            self.post("paymentservice",seq).raise_for_status()
        current = self.client.get("/api/v1/payment-state").json()
        self.assertEqual(current["events"][0]["event_id"],legacy["events"][0]["event_id"])
        self.assertIsNotNone(current["events"][0]["recovered_at"])
        self.assertEqual(self.view()["paymentservice"]["status"],"UP")

    def test_15_minute_stats_and_detail_identify_service_and_sample(self):
        self.post("adservice",1,latency=999).raise_for_status()
        self.now += timedelta(seconds=885)
        self.post("adservice",2,latency=15).raise_for_status()
        self.now += timedelta(seconds=5)
        self.post("adservice",3,0,"error").raise_for_status()
        self.now += timedelta(seconds=5)
        self.post("adservice",4,0,"timeout").raise_for_status()
        self.now += timedelta(seconds=5)
        self.post("adservice",5,None,"unknown").raise_for_status()
        row = self.view()["adservice"]
        self.assertEqual((row["attempt_count"],row["success_count"],row["error_count"],row["timeout_count"]),(3,1,1,1))
        self.assertEqual(row["p95_ms"],15)
        self.assertAlmostEqual(row["error_rate"],2/3)
        sample_id = row["sample"]["sample_id"]
        detail = self.client.get(f"/api/v1/services/adservice/samples/{sample_id}")
        self.assertEqual(detail.json(),row["sample"])
        self.assertEqual(self.client.get(f"/api/v1/services/frontend/samples/{sample_id}").status_code,404)
        self.now += timedelta(seconds=900)
        row = self.view()["adservice"]
        self.assertEqual((row["attempt_count"],row["p95_ms"],row["error_rate"]),(0,None,None))

    def test_fresh_path_warning_and_stale_availability_precedence(self):
        for i in range(3):
            self.post("checkoutservice",2*i).raise_for_status()
            self.post("paymentservice",2*i+1).raise_for_status()
            path = dict(agent_id="checkout-path",boot_id="x",seq=i,source_id="checkoutservice",
                        source_pod_uid="test-pod",destination_id="paymentservice",port=50051,method="tcp_connect",
                        observed_at=self.now.isoformat(),result="success",latency_ms=350)
            self.client.post("/api/v1/path-samples",json=path).raise_for_status()
            self.now += timedelta(seconds=5)
        rows = self.view()
        self.assertEqual([rows[n]["status"] for n in ("checkoutservice","paymentservice")],["WARN","WARN"])
        self.assertEqual(self.client.get("/api/v1/payment-state").json()["status"],"UP")
        self.now += timedelta(seconds=10)
        self.assertEqual(self.view()["paymentservice"]["status"],"UNKNOWN")

    def test_cpu_warn_is_scoped_to_fresh_container_measurement(self):
        start = (self.now-timedelta(minutes=1)).isoformat()
        def resource(seq,cores):
            base = dict(node_id="worker",agent_id="worker",boot_id="cpu",seq=2*seq,
                        observed_at=self.now.isoformat())
            self.client.post("/api/v1/heartbeats",json=base).raise_for_status()
            workload = dict(namespace="boutique",service_id="frontend",pod_uid="pod-a",pod_name="frontend-a",
                            container_name="server",container_started_at=start,cpu_observed_at=self.now.isoformat(),
                            cpu_cores=cores,cpu_limit_cores=0.2)
            self.client.post("/api/v1/resource-snapshots",
                             json=dict(base,seq=2*seq+1,resources=[],container_cpu=[workload])).raise_for_status()
        for seq in range(3):
            resource(seq,0.17)
            self.post("frontend",seq*2).raise_for_status()
            self.post("adservice",seq*2+1).raise_for_status()
            self.now += timedelta(seconds=5)
        rows = self.view()
        self.assertEqual((rows["frontend"]["status"],rows["adservice"]["status"]),("WARN","UP"))
        self.now += timedelta(seconds=10)
        self.post("frontend",99).raise_for_status()
        self.assertEqual(self.view()["frontend"]["status"],"UP")


if __name__=="__main__":
    unittest.main()

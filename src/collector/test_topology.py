"""The map represents observed sockets; a registered service alone has no edges."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient

from src.collector.main import create_app


class TopologyTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.now = datetime(2026, 11, 26, tzinfo=timezone.utc)
        self.client = self.enterContext(TestClient(create_app(Path(directory) / "db", clock=lambda: self.now)))
        self.url = "/api/v1/topology"
        self.raw = self.url + "/observations"
        self.peer = dict(source="checkoutservice", source_pod_uid="checkout-uid", source_ip="10.42.0.10",
                         source_port=55555, destination_ip="10.42.1.5", destination_port=50051,
                         bytes_sent=88, bytes_received=65)

    def post(self, **updates):
        return self.client.post(self.raw, json=dict(destination="paymentservice", destination_pod_uid="pay-uid",
                                observed_at=self.now.isoformat(), peers=[self.peer]) | updates)

    def test_direction_retries_late_data_and_window(self):
        initial = self.client.get(self.url).json()
        self.assertEqual(len(initial["nodes"]), 10)
        self.assertEqual(initial["edges"], [])
        self.assertEqual(self.post().json()["inserted"], 1)
        self.assertEqual(self.post().json()["inserted"], 0)
        frozen = self.client.get(self.url).json()
        edge, = frozen["edges"]
        self.assertEqual((edge["source"], edge["destination"], edge["observations"]),
                         ("checkoutservice", "paymentservice", 1))
        self.now += timedelta(seconds=2)
        self.post(observed_at=frozen["generated_at"], peers=[self.peer | {"source_port": 55556}]).raise_for_status()
        raw = self.client.get(self.raw, params={"end": frozen["generated_at"]}).json()["observations"]
        self.assertEqual([r["source_port"] for r in raw], [55555])
        self.assertEqual(self.client.get(self.url).json()["edges"][0]["observations"], 2)
        self.now += timedelta(seconds=298)
        self.assertEqual(self.client.get(self.url).json()["edges"], [])

    def test_catalog_ports_and_payload_evidence(self):
        for change in ({"source": "redis-cart"}, {"bytes_received": 0}, {"bytes_sent": 0},
                       {"destination_port": 4000}, {"source_ip": "not-an-address"}):
            self.assertEqual(self.post(peers=[self.peer | change]).status_code, 422)
        self.assertEqual(self.post(destination="redis-cart").status_code, 422)
        self.assertEqual(self.post(observed_at=(self.now - timedelta(days=8)).isoformat()).json()["result"], "expired")
        self.assertEqual(self.client.get(self.url).json()["edges"], [])

    def send_path(self, seq, result="success", latency=1, source="checkoutservice", **changes):
        body = dict(agent_id=source, boot_id="boot", seq=seq, source_id=source, source_pod_uid=source + "-pod",
                    destination_id="paymentservice", port=50051, method="tcp_connect", observed_at=self.now.isoformat(),
                    result=result, latency_ms=latency if result == "success" else None)
        response = self.client.post("/api/v1/path-samples", json=body | changes)
        response.raise_for_status()
        return response.json()["result"]

    def send_payment(self, seq, healthy=True):
        response = self.client.post("/api/v1/payment-samples", json=dict(
            agent_id="availability", boot_id="boot", seq=seq, source_id="payment-probe",
            observed_at=self.now.isoformat(), ready_endpoints=int(healthy),
            probe_result="success" if healthy else "timeout", latency_ms=1 if healthy else None))
        response.raise_for_status()

    def graph(self, end=None):
        return self.client.get(self.url, params={"end": end} if end else {}).json()

    def test_quality_window_disjoins_probes_and_freezes_incidents(self):
        self.post().raise_for_status()
        self.post(peers=[self.peer | {"source":"frontend","source_pod_uid":"front-uid","source_ip":"10.42.0.11"}]).raise_for_status()
        self.assertTrue(all(edge["quality"] is None for edge in self.graph()["edges"]))
        for i in range(3):
            self.send_path(i, latency=300+i)
            self.send_path(i, latency=4200, source="payment-probe")
            self.send_payment(i)
            if i < 2:
                self.now += timedelta(seconds=5)
        graph = self.graph()
        warning = graph["edges"][0]["quality"]
        self.assertEqual(warning["status"], "WARN")
        self.assertEqual(graph["payment_availability"]["status"], "UP")
        self.assertIsNone(graph["edges"][1]["quality"])
        self.assertEqual((warning["p95_ms"], warning["attempt_count"], warning["timeout_count"]), (302, 3, 0))
        self.assertEqual(self.send_path(2, latency=302), "duplicate")
        for i in range(3, 6):
            self.now += timedelta(seconds=5)
            self.send_path(i, result="timeout")
            self.send_payment(i)
        self.send_path(6,result="unknown", agent_id="secondary")
        failed = self.graph()
        q = failed["edges"][0]["quality"]
        self.assertEqual((q["status"], q["attempt_count"], q["timeout_count"],q["error_count"]), ("FAILED",6,3,0))
        self.assertEqual(failed["payment_availability"]["status"], "UP")
        raw = self.client.get(self.raw, params={"end":failed["generated_at"]}).json()
        self.assertEqual(failed["payment_availability"]["sample_id"], raw["payment_sample"]["id"])
        self.assertEqual(q["sample_ids"], [s["sample_id"] for s in raw["path_samples"]])
        self.assertEqual(len(raw["path_samples"]),7)
        self.assertEqual({s["source_id"] for s in raw["path_samples"]}, {"checkoutservice"})
        self.now += timedelta(seconds=5)
        self.send_path(7,latency=250)
        self.send_path(0,latency=800, agent_id="late", observed_at=failed["generated_at"])
        self.now += timedelta(seconds=5)
        self.send_path(8,latency=250)
        recovered = self.graph()["edges"][0]["quality"]
        self.assertEqual(recovered["status"], "NORMAL")
        self.assertIn(recovered["recent_recovery"]["event_id"],q["open_event_ids"].values())
        self.assertEqual(self.graph(failed["generated_at"]), failed)
        self.assertEqual(self.graph(graph["generated_at"]), graph)
        self.assertEqual(self.client.get(self.raw, params={"end":failed["generated_at"]}).json(), raw)
        self.now += timedelta(seconds=15)
        self.assertEqual(self.graph()["edges"][0]["quality"]["status"],"UNKNOWN")

    def test_long_block_requires_discovered_route_and_expires_after_recovery(self):
        for i in range(3):
            self.send_path(i, result="timeout")
            self.now += timedelta(seconds=5)
        self.assertEqual(self.graph()["edges"], [])
        self.post().raise_for_status()
        first = self.graph()["edges"][0]
        self.assertEqual(first["visibility_reason"],"observed")
        self.now += timedelta(minutes=5)
        self.send_path(3, result="timeout")
        edge, = self.graph()["edges"]
        self.assertEqual((edge["visibility_reason"],edge["observations"],edge["quality"]["p95_ms"]),
                         ("active_incident",0,None))
        self.assertEqual(edge["last_observed_at"],first["last_observed_at"])
        self.assertEqual(self.client.get(self.raw).json()["observations"], [])
        for i in range(4, 6):
            self.now += timedelta(seconds=5)
            self.send_path(i)
        recovered, = self.graph()["edges"]
        self.assertEqual((recovered["visibility_reason"],recovered["quality"]["status"]), ("recent_recovery","NORMAL"))
        self.now += timedelta(minutes=5)
        self.send_path(6)
        self.assertEqual(self.graph()["edges"], [])

    def test_frozen_independent_payment_status_and_freshness(self):
        self.send_payment(0)
        first = self.graph()
        self.assertEqual(first["payment_availability"]["status"],"UP")
        for i in range(1, 4):
            self.now += timedelta(seconds=5)
            self.send_payment(i,healthy=False)
        failed = self.graph()
        self.assertEqual(failed["payment_availability"]["status"],"DOWN")
        self.assertTrue(failed["payment_availability"]["event_id"])
        self.now += timedelta(seconds=15)
        self.assertEqual(self.graph()["payment_availability"]["status"],"UNKNOWN")
        for i in range(4,6):
            self.now += timedelta(seconds=5)
            self.send_payment(i)
        self.assertEqual(self.graph()["payment_availability"]["status"],"UP")
        self.assertEqual(self.graph(first["generated_at"]), first)
        self.assertEqual(self.graph(failed["generated_at"]), failed)

    def test_dynamic_caller_follows_visible_observations_only(self):
        start = self.now
        fixed = self.graph()["nodes"]
        caller = self.peer | {"source": "l3-cart-reader", "source_pod_uid": "reader-1"}
        self.now += timedelta(seconds=10)
        def report():
            return self.post(observed_at=start.isoformat(), peers=[caller]).json()["inserted"]
        self.assertEqual(report(), 1)
        self.assertEqual(report(), 0)
        self.assertEqual(self.graph(start.isoformat())["nodes"], fixed)
        visible = self.graph()
        self.assertEqual(visible["nodes"], fixed + [{"service_id": "l3-cart-reader"}])
        edge, = visible["edges"]
        self.assertEqual((edge["source"], edge["destination"], edge["observations"], edge["quality"]),
                         ("l3-cart-reader", "paymentservice", 1, None))
        summary = self.client.get("/api/v1/services/summary").json()
        self.assertEqual(sum(summary["counts"].values()), 10)
        self.now = start + timedelta(seconds=300, microseconds=-1)
        self.assertEqual(self.graph()["nodes"], visible["nodes"])
        self.now += timedelta(microseconds=1)
        self.assertEqual((self.graph()["nodes"], self.graph()["edges"]), (fixed, []))
        self.assertEqual(self.graph(visible["generated_at"]), visible)

    def test_dynamic_source_validation(self):
        for name in ("redis-cart", "loadgenerator", "UPPER", "-bad", "bad-", "a.b", "a"*64):
            with self.subTest(name=name):
                self.assertEqual(self.post(peers=[self.peer | {"source": name}]).status_code, 422)
        self.assertEqual(self.post(peers=[self.peer, self.peer | {"source_pod_uid":"new-uid"}]).status_code, 422)
        self.assertEqual(self.graph()["edges"], [])
        self.assertEqual(self.post(peers=[self.peer | {"source":"1"+"a"*62}]).json()["inserted"], 1)

    def test_shipping_quality_and_retention_are_independent_of_payment(self):
        self.post().raise_for_status()
        ship = "shippingservice"
        for i in range(3):
            self.send_path(2*i, latency=2)
            self.send_path(2*i+1, result="timeout", destination_id=ship)
            self.send_path(i, latency=900, source="payment-probe")
            self.now += timedelta(seconds=5)
        # Shipping failure alone cannot create an unobserved edge.
        paid, = self.graph()["edges"]
        self.assertEqual(paid["quality"]["status"], "NORMAL")
        self.post(destination=ship, destination_pod_uid="ship-uid",
                  peers=[self.peer | {"destination_ip":"10.42.1.9"}]).raise_for_status()
        snapshot = self.graph()
        raw = self.client.get(self.raw, params={"end":snapshot["generated_at"]}).json()["path_samples"]
        self.assertEqual({r["source_id"] for r in raw}, {"checkoutservice"})
        self.assertEqual(len(raw),6)
        payment, shipping = [e["quality"] for e in snapshot["edges"]]
        for q in (payment,shipping):
            self.assertEqual(q["sample_ids"], [r["sample_id"] for r in raw if r["destination_id"]==q["destination_id"]])
        self.assertEqual((payment["p95_ms"],payment["timeout_count"],payment["open_event_ids"]), (2,0,{}))
        self.assertEqual((shipping["status"],shipping["p95_ms"],shipping["timeout_count"]), ("FAILED",None,3))
        event = shipping["open_event_ids"]["path-failure-v1"]
        self.now += timedelta(minutes=5)
        self.send_path(7,result="error",destination_id=ship)
        retained, = self.graph()["edges"]
        self.assertEqual((retained["destination"],retained["visibility_reason"]), (ship,"active_incident"))
        for seq in (8,9):
            self.now += timedelta(seconds=5)
            self.send_path(seq,latency=3,destination_id=ship)
        recovered, = self.graph()["edges"]
        self.assertEqual(recovered["quality"]["recent_recovery"]["event_id"], event)
        self.assertEqual(recovered["visibility_reason"],"recent_recovery")
        self.assertEqual(self.graph(snapshot["generated_at"]),snapshot)

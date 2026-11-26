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
        for change in ({"source": "payment-probe"}, {"bytes_received": 0}, {"bytes_sent": 0},
                       {"destination_port": 4000}, {"source_ip": "not-an-address"}):
            self.assertEqual(self.post(peers=[self.peer | change]).status_code, 422)
        self.assertEqual(self.post(destination="redis-cart").status_code, 422)
        self.assertEqual(self.post(observed_at=(self.now - timedelta(days=8)).isoformat()).json()["result"], "expired")
        self.assertEqual(self.client.get(self.url).json()["edges"], [])

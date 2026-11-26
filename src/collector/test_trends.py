"""Public service trends API checks against a temporary SQLite database."""

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from src.collector.common import utc_text
from src.collector.main import create_app


class ServiceTrendsTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.end = datetime(2026, 11, 26, 12, 9, 37, 567890, tzinfo=timezone.utc)
        self.start = self.end - timedelta(minutes=15)
        self.seq = 0
        self.client = self.enterContext(
            TestClient(
                create_app(Path(temp.name) / "metrics.db", source_id="independent", clock=lambda: self.end)
            )
        )

    def trend(self, service="frontend"):
        response = self.client.get(f"/api/v1/services/{service}/trends")
        response.raise_for_status()
        return response.json()

    def probe(self, offset, result="success", latency=1, source="independent", service="frontend"):
        self.seq += 1
        body = {
            "agent_id": "agent",
            "boot_id": "a",
            "seq": self.seq,
            "source_id": source,
            "observed_at": utc_text(self.start + offset),
            "ready_endpoints": 1,
            "probe_result": result,
            "latency_ms": latency,
        }
        if service == "paymentservice":
            path = "/api/v1/payment-samples"
        else:
            path = "/api/v1/service-samples"
            body["service_id"] = service
        self.client.post(path, json=body).raise_for_status()
        return path, body

    def pod(self, uid, cpu, memory_mib, namespace="boutique", service="frontend"):
        return {
            "scope": "pod",
            "namespace": namespace,
            "service_id": service,
            "pod_uid": uid,
            "pod_name": uid,
            "cpu_cores": cpu,
            "memory_bytes": int(memory_mib * 2**20) if memory_mib is not None else None,
            "rx_bytes": None,
            "tx_bytes": None,
            "rx_bytes_per_second": None,
            "tx_bytes_per_second": None,
        }

    def snapshot(self, node, seconds, *resources):
        self.seq += 1
        body = {
            "agent_id": node,
            "boot_id": "b",
            "seq": self.seq,
            "node_id": node,
            "observed_at": utc_text(self.start + timedelta(seconds=seconds)),
            "resources": resources,
        }
        reply = self.client.post("/api/v1/resource-snapshots", json=body)
        self.assertEqual(reply.status_code, 200, reply.text)
        return body

    def test_empty_catalog_and_exact_nonrounded_edges(self):
        data = self.trend()
        self.assertEqual(
            (data["window_start"], data["window_end"], data["bucket_seconds"]),
            (utc_text(self.start), utc_text(self.end), 60),
        )
        self.assertEqual(len(data["buckets"]), 15)
        for i, bucket in enumerate(data["buckets"]):
            self.assertEqual(
                bucket,
                {
                    "start": utc_text(self.start + timedelta(minutes=i)),
                    "end": utc_text(self.start + timedelta(minutes=i + 1)),
                    "cpu_cores": None,
                    "memory_mib": None,
                    "p95_ms": None,
                    "attempt_count": 0,
                    "timeout_count": None,
                },
            )
        self.assertEqual(self.client.get("/api/v1/services/redis-cart/trends").status_code, 404)

    def test_probe_boundaries_sources_and_legacy_payment(self):
        us = timedelta(microseconds=1)
        minute = timedelta(minutes=1)
        self.probe(-us)
        path, body = self.probe(timedelta(0), latency=20)
        self.assertEqual(self.client.post(path, json=body).json(), {"result": "duplicate"})
        self.probe(minute - us, "error", None)
        self.probe(minute, "timeout", None)
        self.probe(minute, "unknown", None)
        self.probe(minute, "success", 500, source="other-source")
        self.probe(minute, service="cartservice")
        self.probe(2 * minute, "unknown", None)
        self.probe(15 * minute - us, latency=0)
        self.probe(15 * minute, latency=1000)
        self.probe(minute, "success", None, service="paymentservice")  # pre-extension payment contract
        self.probe(minute, "error", 888, service="paymentservice")
        data = self.trend()["buckets"]
        fields = ("p95_ms", "timeout_count", "attempt_count")
        self.assertEqual(
            [tuple(data[i][f] for f in fields) for i in (0, 1, 2, 14)],
            [(20, 0, 2), (None, 1, 1), (None, None, 0), (0, 0, 1)],
        )
        payment = self.trend("paymentservice")["buckets"][1]
        self.assertEqual(tuple(payment[f] for f in fields), (None, 0, 2))

    def test_nearest_rank_over_success_latencies(self):
        for n in range(1, 21):
            self.probe(timedelta(seconds=n), latency=n)
        self.probe(timedelta(seconds=21), "timeout", None)
        point = self.trend()["buckets"][0]
        self.assertEqual((point["p95_ms"], point["attempt_count"], point["timeout_count"]), (19, 21, 1))

    def test_node_means_replica_sum_and_placement_changes(self):
        self.snapshot("n1", -1, self.pod("before", 99, 99))
        self.snapshot(
            "n1",
            0,
            self.pod("p1", 1, 2),
            self.pod("p2", 2, 4),
            self.pod("p3", 90, 80, namespace="outside"),
            self.pod("p4", 50, 60, service="adservice"),
        )
        self.snapshot("n1", 5, self.pod("p1", 3, 6))
        self.snapshot("n1", 10, self.pod("other", 60, 60, service="adservice"))
        self.snapshot("n1", 10, self.pod("ignored-second", 90, 90))
        body = self.snapshot("n2", 58, self.pod("p5", 5, 1.5))
        self.assertEqual(
            self.client.post("/api/v1/resource-snapshots", json=body).json()["result"], "duplicate"
        )
        self.snapshot("n1", 60, self.pod("p6", 0, 0))
        self.snapshot("n1", 900, self.pod("end", 90, 90))
        data = self.trend()["buckets"]
        self.assertEqual((data[0]["cpu_cores"], data[0]["memory_mib"]), (7, 5.5))
        self.assertEqual((data[1]["cpu_cores"], data[1]["memory_mib"]), (0, 0))
        self.assertIsNone(data[-1]["cpu_cores"])

    def test_missing_replica_metric_independent_of_other_metric(self):
        self.snapshot("n1", 0, self.pod("p1", 4, 2), self.pod("p2", None, 3))
        self.snapshot("n1", 5)
        self.snapshot("n2", 0, self.pod("p3", 1, 1))
        first = self.trend()["buckets"][0]
        self.assertEqual((first["cpu_cores"], first["memory_mib"]), (None, 3.5))
        self.snapshot("n1", 15, self.pod("p2", 2, None))
        first = self.trend()["buckets"][0]
        self.assertEqual((first["cpu_cores"], first["memory_mib"]), (2, 3.5))

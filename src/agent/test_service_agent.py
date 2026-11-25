import asyncio
import io
import json
import socket
import unittest
from unittest.mock import AsyncMock, Mock, patch

import service_agent as agent


def endpoints(service, items):
    return {"metadata": {"labels": {"kubernetes.io/service-name": service}}, "endpoints": items}


class ReadyTests(unittest.TestCase):
    def test_one_list_and_per_service_missing_readiness(self):
        ready = {"targetRef": {"uid": "a"}, "conditions": {"ready": True}}
        bad = {"targetRef": {"uid": "b"}, "conditions": {}}
        items = [endpoints("frontend", [ready]), endpoints("frontend", [ready]),
                 endpoints("paymentservice", None), endpoints("adservice", [bad]),
                 endpoints("redis-cart", [ready])]
        with patch.object(agent.payment_agent, "read_slice_list", return_value={"kind": "EndpointSliceList", "items": items}) as read, self.assertLogs():
            counts = agent.read_ready_counts()
        read.assert_called_once_with(agent.SLICE_LIST)
        self.assertEqual(set(counts), set(agent.SERVICES))
        self.assertEqual(counts["frontend"], 1)
        self.assertIsNone(counts["adservice"])
        self.assertEqual(counts["paymentservice"], 0)
        self.assertEqual(counts["emailservice"], 0)

    def test_incomplete_list_and_api_error_are_missing(self):
        partial = {"kind": "EndpointSliceList", "metadata": {"continue": "more"}, "items": []}
        for response in (partial, PermissionError("forbidden")):
            with patch.object(agent.payment_agent, "read_slice_list", side_effect=[response]), self.assertLogs():
                self.assertEqual(agent.read_ready_counts(), dict.fromkeys(agent.SERVICES))


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_frontend_requests_only_health_path_and_accepts_2xx(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 80))
        with patch.object(agent.payment_agent, "resolve_address", AsyncMock(return_value=address)):
            for headers, result in [(b"HTTP/1.1 204 No Content\r\n\r\n", "success"),
                                    (b"HTTP/1.1 302 Found\r\nLocation: /\r\n\r\n", "error"),
                                    (b"HTTP/1.1 503 Service Unavailable\r\n\r\n", "error"),
                                    (b"not-http\r\n\r\n", "error"), (b"", "error")]:
                reader = asyncio.StreamReader()
                reader.feed_data(headers)
                reader.feed_eof()
                writer = Mock(drain=AsyncMock())
                with patch.object(asyncio, "open_connection", AsyncMock(return_value=(reader, writer))):
                    outcome, latency = await agent.check("frontend")
                self.assertEqual(outcome, result)
                self.assertEqual(latency is not None, result == "success")
                self.assertEqual(writer.write.call_args.args[0].splitlines()[0], b"GET /_healthz HTTP/1.1")
                writer.close.assert_called_once()

    async def test_http_timeout_and_dns_unknown(self):
        address = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 80))
        with patch.object(agent.payment_agent, "resolve_address", AsyncMock(return_value=None)):
            self.assertEqual(await agent.check("frontend"), ("unknown", None))
        writer = Mock(drain=AsyncMock())
        with patch.object(agent.payment_agent, "resolve_address", AsyncMock(return_value=address)), \
             patch.object(asyncio, "open_connection", AsyncMock(return_value=(asyncio.StreamReader(), writer))):
            result = await agent.http_health("frontend", 80, asyncio.get_running_loop().time() + 0.03)
        self.assertEqual(result, ("timeout", None))
        writer.close.assert_called_once()

    async def test_ticks_run_in_parallel_preserve_payment_and_retry_only_failed_post(self):
        checked, released = [], asyncio.Event()
        def arrive(host):
            checked.append(host)
            if len(checked) == len(agent.SERVICES):
                released.set()
        async def tcp(*, host, port, deadline):
            arrive(host)
            await asyncio.wait_for(released.wait(), 0.5)
            self.assertEqual(port, agent.SERVICES[host.split(".")[0]][1])
            if host.startswith("adservice."):
                raise OSError("local socket unavailable")
            if host.startswith("emailservice."):
                return "timeout", None
            return "success", 0.5
        async def http(host, port, deadline):
            arrive(host)
            await asyncio.wait_for(released.wait(), 0.5)
            return "success", 2.5
        attempts = []
        def receive(req, timeout):
            sample = json.loads(req.data)
            attempts.append((req.full_url, sample, req.data))
            if sample.get("service_id") == "emailservice":
                raise ConnectionResetError("lost collector response")
            return io.BytesIO()

        listing = {"kind": "EndpointSliceList", "items": []}
        with patch.object(agent.payment_agent, "read_slice_list", return_value=listing) as read, \
             patch.object(agent, "http_health", side_effect=http), patch.object(agent.payment_agent, "probe", side_effect=tcp), \
             patch.object(agent.payment_agent, "urlopen", side_effect=receive), patch("builtins.print"), self.assertLogs():
            for slot in (1, 3):
                checked.clear()
                released.clear()
                await agent.run_tick("node", "boot", "payment-probe", slot, f"2026-11-26T00:00:{(slot-1)*5:02}Z")
        self.assertEqual(read.call_count, 2)
        self.assertEqual(len(attempts), 22)
        per_seq = {}
        for url, sample, data in attempts:
            key = sample["seq"]
            self.assertEqual(per_seq.setdefault(key, (url, data)), (url, data))
            if url == agent.payment_agent.COLLECTOR_URL:
                self.assertNotIn("service_id", sample)
                self.assertEqual(sample["probe_result"], "success")
            else:
                self.assertEqual(url, agent.SERVICE_URL)
                self.assertNotEqual(sample["service_id"], "paymentservice")
                if sample["service_id"] in ("adservice", "emailservice"):
                    self.assertIsNone(sample["latency_ms"])
                    self.assertEqual(sample["probe_result"], {"adservice": "unknown", "emailservice": "timeout"}[sample["service_id"]])
        self.assertEqual(set(per_seq), set(range(1, 11)) | set(range(21, 31)))
        self.assertEqual(sum(url == agent.payment_agent.COLLECTOR_URL for url, _, _ in attempts), 2)


if __name__ == "__main__":
    unittest.main()

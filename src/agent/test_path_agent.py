import asyncio
import io
import json
from socket import AF_INET, SOCK_STREAM, gaierror
import unittest
from unittest.mock import AsyncMock, patch

from src.agent import path_agent, payment_agent


async def two_slots():
    yield 1, "2026-11-25T01:00:00.001+00:00"
    yield 3, "2026-11-25T01:00:10.001+00:00"


class PathAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_sources_publish_exact_payloads(self):
        keys = {"agent_id", "boot_id", "seq", "source_id", "source_pod_uid", "destination_id",
                "port", "method", "observed_at", "result", "latency_ms"}
        boots = set()
        for source, uid in [("checkoutservice", "checkout-uid"), ("payment-probe", "independent-uid")]:
            destinations = (["paymentservice", "shippingservice"] if source == "checkoutservice"
                            else ["paymentservice"])
            started = []
            async def attempt(*, host, port, deadline):
                started.append((host, port, deadline))
                await asyncio.sleep(0)
                if source == "checkoutservice":
                    self.assertEqual(len(started) % 2, 0, "both probes must start concurrently")
                return ("timeout", None) if host.startswith("shipping") else ("success", 250.0001)
            with patch.object(path_agent, "observation_slots", two_slots), \
                 patch.object(path_agent, "probe", attempt), \
                 patch.object(payment_agent, "urlopen", side_effect=lambda *a, **kw: io.BytesIO()) as posts, \
                 patch("builtins.print"):
                await path_agent.run(source, uid)
            payloads = []
            for call in posts.call_args_list:
                req = call.args[0]
                self.assertEqual(req.get_method(), "POST")
                self.assertEqual(req.full_url, "http://collector.monitoring.svc:8000/api/v1/path-samples")
                body = json.loads(req.data)
                self.assertEqual(set(body), keys)
                self.assertEqual((body["source_id"], body["source_pod_uid"]), (source, uid))
                self.assertEqual((body["port"], body["method"]), (50051, "tcp_connect"))
                payloads.append(body)
            payloads.sort(key=lambda p: p["seq"])
            self.assertEqual([p["destination_id"] for p in payloads], destinations * 2)
            self.assertEqual([p["seq"] for p in payloads], [1, 2, 5, 6] if len(destinations) == 2 else [1, 3])
            for p, (host, port, _) in zip(payloads, started):
                self.assertEqual((host, port), (p["destination_id"] + ".boutique.svc", p["port"]))
                expected = ("timeout", None) if p["destination_id"] == "shippingservice" else ("success", 250.0001)
                self.assertEqual((p["result"], p["latency_ms"]), expected)
            if len(destinations) == 2:
                for i in (0, 2):
                    self.assertEqual(payloads[i]["observed_at"], payloads[i+1]["observed_at"])
                    self.assertEqual(started[i][2], started[i+1][2])
            self.assertEqual(len({p["boot_id"] for p in payloads}), 1)
            boots.add(payloads[0]["boot_id"])
        self.assertEqual(len(boots), 2)

    async def test_tcp_attempt_reuses_no_connection_and_classifies_failures(self):
        loop = asyncio.get_running_loop()
        address = (AF_INET, SOCK_STREAM, 0, "", ("127.0.0.1", 50051))
        with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[address])) as lookup:
            for error, expected in [(None, "success"), (ConnectionRefusedError(), "error"), (TimeoutError(), "timeout")]:
                with self.subTest(expected=expected), patch.object(loop, "sock_connect", AsyncMock(side_effect=error)) as connect:
                    outcome, latency = await payment_agent.probe(deadline=loop.time() + 1)
                    self.assertEqual(outcome, expected)
                    if outcome == "success":
                        self.assertGreaterEqual(latency, 0)
                    else:
                        self.assertIsNone(latency)
                    connection, target = connect.call_args.args
                    self.assertEqual(target, address[4])
                    self.assertEqual(connection.fileno(), -1)
            self.assertEqual(lookup.call_args.args[:2], ("paymentservice.boutique.svc", 50051))
        with patch.object(loop, "getaddrinfo", AsyncMock(side_effect=gaierror())), self.assertLogs():
            self.assertEqual(await payment_agent.probe(deadline=loop.time() + 1), ("unknown", None))

    async def test_dns_and_connect_share_the_attempt_deadline(self):
        loop = asyncio.get_running_loop()
        async def lookup(*args, **kwargs):
            await asyncio.sleep(0.02)
            return [(AF_INET, SOCK_STREAM, 0, "", ("127.0.0.1", 50051))]
        with patch.object(loop, "getaddrinfo", lookup), patch.object(loop, "sock_connect", AsyncMock()) as connect, self.assertLogs():
            self.assertEqual(await payment_agent.probe(deadline=loop.time() + 0.005), ("unknown", None))
            connect.assert_not_awaited()
        async def slow_connect(*args):
            await asyncio.sleep(0.1)
        with patch.object(loop, "getaddrinfo", lookup), patch.object(loop, "sock_connect", slow_connect):
            self.assertEqual(await payment_agent.probe(deadline=loop.time() + 0.06), ("timeout", None))

    async def test_retry_and_unconfigured_identity(self):
        with patch.object(payment_agent, "urlopen", side_effect=[TimeoutError(), io.BytesIO()]) as post, self.assertLogs():
            self.assertTrue(payment_agent.publish({"seq": 7}, path_agent.COLLECTOR_URL))
        self.assertEqual(post.call_args_list[0].args[0].data, post.call_args_list[1].args[0].data)
        for source, uid in [("frontend", "uid"), ("checkoutservice", "")]:
            with self.assertRaises(ValueError):
                await path_agent.run(source, uid)


if __name__ == "__main__":
    unittest.main()

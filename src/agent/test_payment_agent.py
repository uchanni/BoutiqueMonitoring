import io
import json
import socket
import unittest
from unittest.mock import AsyncMock, patch

import payment_agent as agent


class EndpointTests(unittest.TestCase):
    def test_count_ready_pods_across_slices(self):
        pod = {"conditions": {"ready": True}, "targetRef": {"uid": "a"}}
        unavailable = {"conditions": {"ready": False}}
        slices = [{"endpoints": [pod]}, {"endpoints": [pod, unavailable]}]
        self.assertEqual(agent.ready_count({"kind": "EndpointSliceList", "items": slices}), 1)

    def test_controller_serialized_empty_slice(self):
        self.assertEqual(agent.ready_count({"kind": "EndpointSliceList", "items": [{"endpoints": None}]}), 0)
        with self.assertRaises(KeyError):
            agent.ready_count({"kind": "EndpointSliceList", "items": [{}]})

    def test_empty_list_and_failed_api_read(self):
        self.assertEqual(agent.ready_count({"kind": "EndpointSliceList", "items": []}), 0)
        with patch("payment_agent.Path.read_text", side_effect=PermissionError), self.assertLogs():
            self.assertIsNone(agent.read_endpoints())

    def test_retry_keeps_same_payload(self):
        sample = {"agent_id": "node", "boot_id": "a", "seq": 5}
        with patch("payment_agent.urlopen", side_effect=[TimeoutError(), io.BytesIO()]) as post:
            with self.assertLogs():
                self.assertTrue(agent.publish(sample))
        self.assertEqual(post.call_count, 2)
        self.assertEqual([json.loads(c.args[0].data) for c in post.call_args_list], [sample, sample])


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_and_dns_results(self):
        import asyncio
        loop = asyncio.get_running_loop()
        address = (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 50051))
        with patch.object(loop, "getaddrinfo", AsyncMock(return_value=[address])):
            for error, result in [(None, "success"), (TimeoutError(), "timeout"), (ConnectionRefusedError(), "error")]:
                with self.subTest(result=result), patch.object(loop, "sock_connect", AsyncMock(side_effect=error)):
                    outcome, latency = await agent.probe()
                    self.assertEqual(outcome, result)
                    if result == "success":
                        self.assertGreaterEqual(latency, 0)
                    else:
                        self.assertIsNone(latency)
        with patch.object(loop, "getaddrinfo", AsyncMock(side_effect=socket.gaierror)), self.assertLogs():
            self.assertEqual(await agent.probe(), ("unknown", None))


if __name__ == "__main__":
    unittest.main()

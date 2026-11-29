import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch

from src.agent import payment_agent, product_agent


FORM = b'<input VALUE="OLJCESPC7Z" name="product_id" TYPE="hidden">'


class ProductObservationTests(unittest.TestCase):
    def test_expected_product_and_status_are_both_required(self):
        for status, body, expected in [
            (200, FORM, ("success", None)),
            (200, b'<input type name="product_id" value="OLJCESPC7Z">', ("invalid_body", "product form missing")),
            (200, FORM.replace(b"OLJCESPC7Z", b"wrong") + b"OLJCESPC7Z", ("invalid_body", "product form missing")),
            (200, FORM + b" " * product_agent.BODY_LIMIT, ("invalid_body", "product page exceeds size limit")),
            (500, b"could not retrieve cart grpc status (private)", ("http_error", "could not retrieve cart")),
            (500, b"private diagnostic text", ("http_error", "HTTP 500")),
            (302, FORM, ("http_error", "HTTP 302")),
        ]:
            with self.subTest(status=status, expected=expected):
                self.assertEqual(product_agent.classify(status, body), expected)

    def test_single_get_keeps_http_or_transport_evidence(self):
        for status, body, remaining, expected in [
            (200, FORM, 0, "success"),
            (200, FORM, 5, "transport_error"),
            (None, TimeoutError(), None, "timeout"),
            (None, ConnectionRefusedError(), None, "transport_error"),
            (200, TimeoutError(), None, "timeout"),
            (500, TimeoutError(), None, "http_error"),
            (307, b"", 0, "http_error"),
        ]:
            with self.subTest(status=status, expected=expected), \
                 patch.object(product_agent.http.client, "HTTPConnection") as factory:
                connection = factory.return_value
                if status is None:
                    connection.getresponse.side_effect = body
                else:
                    response = connection.getresponse.return_value.__enter__.return_value
                    response.status, response.length = status, remaining
                    if isinstance(body, Exception):
                        response.read.side_effect = body
                    else:
                        response.read.return_value = body
                sample = product_agent.observe()
                self.assertEqual(sample["result"], expected)
                self.assertEqual(sample["http_status"], status)
                self.assertEqual(sample["body_verified"], expected == "success")
                self.assertLessEqual(datetime.fromisoformat(sample["observed_at"]),
                                     datetime.fromisoformat(sample["finished_at"]))
                self.assertGreaterEqual(sample["duration_ms"], 0)
                connection.request.assert_called_once()
                self.assertEqual(connection.request.call_args.args, ("GET", "/product/OLJCESPC7Z"))
                connection.close.assert_called_once()


class ProductIdentityTests(unittest.IsolatedAsyncioTestCase):
    async def test_post_retry_and_restart_never_duplicate_get(self):
        async def slots():
            yield 1, "unused"
            yield 3, "unused"

        with patch.object(product_agent, "observation_slots", slots), \
             patch.object(product_agent, "observe", return_value={"result": "success"}) as get, \
             patch.object(payment_agent, "urlopen", side_effect=[
                 TimeoutError(), io.BytesIO(), io.BytesIO(), io.BytesIO(), io.BytesIO(),
             ]) as post, self.assertLogs(), patch("builtins.print"):
            await product_agent.run("pod-123")
            await product_agent.run("pod-123")
        posts = [call.args[0] for call in post.call_args_list]
        self.assertEqual(get.call_count, 4)
        self.assertEqual(posts[0].data, posts[1].data)
        samples = [json.loads(req.data) for req in posts]
        self.assertEqual([s["seq"] for s in samples], [1, 1, 3, 1, 3])
        self.assertNotEqual(samples[0]["boot_id"], samples[-1]["boot_id"])
        self.assertEqual({s["source_id"] for s in samples}, {"product-probe"})
        self.assertEqual({s["agent_id"] for s in samples}, {"product-probe/pod-123"})
        self.assertEqual({req.full_url for req in posts}, {product_agent.COLLECTOR_URL})

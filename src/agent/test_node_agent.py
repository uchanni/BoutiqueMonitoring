import asyncio
from datetime import datetime, timezone
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import node_agent as agent


def stats(second, rx, tx, uid="uid-a"):
    return {"startTime": "2026-11-24T10:00:00Z",
            "podRef": {"uid": uid, "namespace": "boutique"},
            "cpu": {"usageNanoCores": 125000000}, "memory": {"workingSetBytes": 2048},
            "network": {"name": "eth0", "time": f"2026-11-24T11:00:{second:02}Z", "rxBytes": rx, "txBytes": tx}}


def pod(uid="uid-a", app="paymentservice", node="worker", namespace="boutique"):
    return {"metadata": {"namespace": namespace, "name": "sample", "uid": uid, "labels": {"app": app}},
            "spec": {"nodeName": node}}


def make(second, rx, tx, previous=None, uid="uid-a"):
    record = stats(second, rx, tx, uid)
    summary = {"node": dict(record, nodeName="worker"), "pods": [record]}
    now = agent.network_reading(record["network"]["time"], None, None).ns
    with patch.object(agent.time, "time_ns", return_value=now):
        return agent.records("worker", summary, [pod(uid)], previous or {})


class ResourceTest(unittest.TestCase):
    def test_units_and_real_source_interval(self):
        first, _, history = make(1, 100, 200)
        self.assertEqual(first[0]["scope"], "node")
        self.assertIsNone(first[0]["pod_uid"])
        self.assertIsNone(first[0]["service_id"])
        self.assertIsNone(first[1]["rx_bytes_per_second"])
        second, raw, _ = make(11, 120, 270, history)
        self.assertEqual(second[1]["cpu_cores"], 0.125)
        self.assertEqual(second[1]["memory_bytes"], 2048)
        self.assertEqual(second[1]["rx_bytes"], 120)
        self.assertEqual(second[1]["tx_bytes"], 270)
        self.assertEqual(second[1]["rx_bytes_per_second"], 2)
        self.assertEqual(second[1]["tx_bytes_per_second"], 7)
        self.assertEqual(raw[1]["network_time"], "2026-11-24T11:00:11Z")

    def test_counter_reset_is_directional_and_new_uid_has_no_rate(self):
        _, _, history = make(1, 100, 200)
        middle, _, history = make(6, 20, 220, history)
        self.assertIsNone(middle[1]["rx_bytes_per_second"])
        self.assertEqual(middle[1]["tx_bytes_per_second"], 4)
        after, _, _ = make(11, 40, 230, history)
        self.assertEqual(after[1]["rx_bytes_per_second"], 4)
        replaced, _, _ = make(11, 40, 230, history, "uid-b")
        self.assertIsNone(replaced[1]["tx_bytes_per_second"])

    def test_repeat_and_late_source_time_do_not_advance_baseline(self):
        _, _, history = make(20, 500, 200)
        for second in (20, 15):
            values, _, history = make(second, 490, 190, history)
            self.assertIsNone(values[0]["rx_bytes_per_second"])
        values, _, _ = make(25, 550, 220, history)
        self.assertIsNone(values[0]["rx_bytes_per_second"])  # conflicting baseline

    def test_cached_interval_with_fractional_source_seconds(self):
        def frame(stamp, rx, tx, previous, age=0, iface="eth0", started="boot"):
            record = stats(0, rx, tx)
            record["network"].update(time=stamp, name=iface)
            record["startTime"] = started
            reading = agent.network_reading(stamp, rx, tx)
            with patch.object(agent.time, "time_ns", return_value=reading.ns + age):
                rows, _, history = agent.records("worker", {"node": dict(record, nodeName="worker"),
                                                 "pods": [record]}, [pod()], previous)
            return rows[1], history
        start = "2026-11-24T11:00:00.123456788Z"
        end = "2026-11-24T11:00:00.123456789Z"
        _, first = frame(start, 10, 20, {})
        row, history = frame(end, 11, 20, first)
        self.assertEqual(row["network_rate_status"], "measured")
        self.assertAlmostEqual(row["rx_bytes_per_second"], 1e9, delta=.001)
        self.assertEqual(row["tx_bytes_per_second"], 0)
        repeated, _ = frame(end, 11, 20, history, agent.MAX_END_AGE_NS)
        self.assertEqual(repeated, dict(row, network_rate_status="reused"))
        for options in [dict(age=agent.MAX_END_AGE_NS+1), dict(age=-1), dict(iface="eth1"), dict(started="new")]:
            missing, _ = frame(end, 11, 20, history, **options)
            self.assertEqual(missing["network_rate_status"], "unavailable")
            self.assertIsNone(missing["network_interval_end"])
        late, _ = frame("2026-11-24T11:00:31Z", 20, 30, history)
        self.assertEqual(late["network_rate_status"], "unavailable")
        partial, cache = frame("2026-11-24T11:00:03Z", None, 20, history)
        self.assertIsNone(partial["rx_bytes_per_second"])
        self.assertEqual(partial["tx_bytes_per_second"], 0)
        replay, _ = frame("2026-11-24T11:00:03Z", None, 20, cache)
        self.assertEqual(replay, dict(partial, network_rate_status="reused"))

    def test_regression_and_conflict_cannot_resurrect_previous_interval(self):
        def reading(second, rx, tx):
            return agent.network_reading(f"2026-11-24T11:00:{second:02}Z", rx, tx)
        first, last = reading(0, 1, 3), reading(30, 10, 12)
        measured, status = agent.network_interval(last, first, last.ns)
        self.assertEqual(status, "measured")  # inclusive 30-second interval
        for bad in (reading(28, 9, 11), reading(30, 9, 12)):
            prior, status = agent.network_interval(bad, measured, last.ns)
            self.assertEqual(status, "unavailable")
            _, repeated = agent.network_interval(last, prior, last.ns)
            self.assertEqual(repeated, "unavailable")
        for invalid in ("2026-11-24T11:65:10Z", None, "", "2026-11-24T11:00:00"):
            self.assertIsNone(agent.network_reading(invalid, 12, 13))
        self.assertEqual(agent.network_interval(None, measured, last.ns), (None, "unavailable"))

    def test_label_namespace_node_uid_and_missing_fields(self):
        good = stats(1, 3, 4)
        wrong = deepcopy(good)
        wrong["podRef"]["uid"] = "old"
        summary = {"node": {"nodeName": "worker"}, "pods": [wrong]}
        pods = [pod(), pod(app="redis-cart"), pod(app="loadgenerator"), pod(node="elsewhere"), pod(namespace="default")]
        values, _, _ = agent.records("worker", summary, pods, {})
        self.assertEqual(len(values), 2)
        self.assertEqual(values[1]["service_id"], "paymentservice")
        self.assertIsNone(values[1]["cpu_cores"])
        self.assertIsNone(values[1]["memory_bytes"])
        self.assertIsNone(values[1]["rx_bytes"])
        with self.assertRaises(ValueError):
            agent.records("other", summary, pods, {})


class DeliveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_envelope_and_reuse_share_one_clock_at_ttl_boundary(self):
        stamps = [datetime(2026, 11, 24, 11, 0, s, us, timezone.utc)
                  for s, us in [(1, 0), (6, 0), (26, 0), (26, 1)]]
        summaries = []
        for second in (1, 6, 6, 6):
            record = stats(second, second * 3, 0)
            summaries.append({"node": dict(record, nodeName="worker"), "pods": [record]})
        emitted = []

        async def repeat(action):
            for _ in stamps:
                await action()

        async def capture(path, sample, raw):
            emitted.append((path, sample, raw))

        with patch.object(agent, "read_summary", side_effect=summaries), \
             patch.object(agent, "read_pods", return_value=([pod()], {})), \
             patch.object(agent, "periodic", repeat), patch.object(agent, "publish", capture), \
             patch.object(agent, "utc_now", return_value="2026-11-24T11:00:00Z"), \
             patch.object(agent, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = stamps
            await agent.run("worker", "127.0.0.1", 4)
        self.assertEqual([s["seq"] for _, s, _ in emitted], list(range(1, 9)))
        frames = [(s, raw) for path, s, raw in emitted if path == "resource-snapshots"]
        self.assertEqual([s["resources"][1]["network_rate_status"] for s, _ in frames],
                         ["unavailable", "measured", "reused", "unavailable"])
        for (sample, raw), stamp in zip(frames, stamps):
            self.assertEqual(datetime.fromisoformat(sample["observed_at"]), stamp)
            self.assertEqual([r["startTime"] for r in raw], ["2026-11-24T10:00:00Z"] * 2)

    async def test_query_failure_and_slow_read_leave_heartbeat_running(self):
        seen = []
        import threading
        suspended = threading.Event()
        read_started = threading.Event()
        def read_worker(*_):
            if not read_started.is_set():
                read_started.set()
                raise OSError("kubelet unavailable")
            suspended.wait(1)
            return {"node": {"nodeName": "worker"}, "pods": []}
        async def deliver(path, sample, evidence):
            seen.append((path, sample))
        real_periodic = agent.periodic
        with patch.object(agent, "periodic", lambda action: real_periodic(action, 0.02)), \
             patch.object(agent, "read_summary", side_effect=read_worker), \
             patch.object(agent, "read_pods", return_value=([], {})), \
             patch.object(agent, "publish", side_effect=deliver), self.assertLogs():
            job = asyncio.create_task(agent.run("worker", "127.0.0.1", 0))
            try:
                async with asyncio.timeout(1):
                    while len(seen) < 4:
                        await asyncio.sleep(0.01)
                self.assertEqual({name for name, _ in seen}, {"heartbeats"})
                suspended.set()
                async with asyncio.timeout(1):
                    while not any(name == "resource-snapshots" for name, _ in seen):
                        await asyncio.sleep(0.01)
            finally:
                suspended.set()
                job.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await job
        payloads = [sample for _, sample in seen]
        self.assertEqual(len({s["boot_id"] for s in payloads}), 1)
        self.assertEqual([s["seq"] for s in payloads], list(range(1, len(payloads) + 1)))
        self.assertEqual(set(payloads[0]), {"agent_id", "node_id", "boot_id", "seq", "observed_at"})

    async def test_identical_payload_on_post_retry(self):
        sample = {"agent_id": "worker", "boot_id": "a", "seq": 3, "observed_at": agent.utc_now(), "node_id": "worker"}
        with patch.object(agent, "send", side_effect=[TimeoutError, 201]) as send, \
             patch("builtins.print"), self.assertLogs():
            await agent.publish("heartbeats", sample)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        self.assertEqual(json.loads(send.call_args.args[1]), sample)


if __name__ == "__main__":
    unittest.main()

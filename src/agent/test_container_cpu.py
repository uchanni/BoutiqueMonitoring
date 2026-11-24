import json
import unittest
from unittest.mock import patch

import node_agent as agent


def workload(uid, app, limit="200m"):
    return {"metadata": {"namespace": "boutique", "name": f"{app}-pod", "uid": uid, "labels": {"app": app}},
            "spec": {"nodeName": "worker", "containers": [
                {"name": "sidecar", "resources": {"limits": {"cpu": "2"}}},
                {"name": "server", "resources": {"requests": {"cpu": "50m"}, "limits": {"cpu": limit}}},
            ]}}


def measurement(uid, nanos=160000000):
    return {"podRef": {"uid": uid, "namespace": "boutique"}, "cpu": {"usageNanoCores": 900000000},
            "containers": [
                {"name": "sidecar", "cpu": {"usageNanoCores": 700000000}},
                {"name": "server", "startTime": "2026-11-24T11:40:00Z",
                 "cpu": {"usageNanoCores": nanos, "time": "2026-11-24T11:45:37.123456789Z"}}]}


def snapshot(pods, stats):
    return agent.snapshot_records("worker", {"node": {"nodeName": "worker"}, "pods": stats}, pods, {})[0]


class ContainerCpuTests(unittest.TestCase):
    def test_target_control_and_legacy_resource_row(self):
        pods = [workload("front-1", "frontend"), workload("pay-1", "paymentservice")]
        front = measurement("front-1")
        payment = measurement("pay-1", 0)
        body = snapshot(pods, [payment, front])
        self.assertEqual(body["container_cpu"], [
            {"namespace": "boutique", "service_id": app, "pod_uid": uid, "pod_name": f"{app}-pod",
             "container_name": "server", "container_started_at": "2026-11-24T11:40:00Z",
             "cpu_observed_at": "2026-11-24T11:45:37.123456789Z", "cpu_cores": cores, "cpu_limit_cores": 0.2}
            for uid, app, cores in [("front-1", "frontend", 0.16), ("pay-1", "paymentservice", 0.0)]])
        self.assertEqual(body["resources"][1]["cpu_cores"], 0.9)
        self.assertNotIn("container_name", body["resources"][1])

    def test_target_list_and_exclusions(self):
        pods = [workload(app, app) for app in agent.APPS | {"redis-cart", "loadgenerator"}]
        no_server = workload("missing", "frontend")
        no_server["spec"]["containers"].pop()
        body = snapshot(pods + [no_server], [measurement(p["metadata"]["uid"]) for p in pods])
        self.assertCountEqual([row["service_id"] for row in body["container_cpu"]], agent.APPS)

    def test_replacement_missing_limit_and_missing_cpu(self):
        current = workload("new", "frontend")
        del current["spec"]["containers"][1]["resources"]["limits"]
        row = snapshot([current], [measurement("old")])["container_cpu"][0]
        self.assertIsNone(row["cpu_cores"])
        self.assertIsNone(row["cpu_observed_at"])
        self.assertIsNone(row["container_started_at"])
        self.assertIsNone(row["cpu_limit_cores"])
        measured = measurement("new")
        measured["containers"][1]["cpu"] = {"usageCoreNanoSeconds": 89999999}
        row = snapshot([current], [measured])["container_cpu"][0]
        self.assertIsNone(row["cpu_cores"])
        self.assertIsNone(row["cpu_observed_at"])
        self.assertEqual(row["container_started_at"], "2026-11-24T11:40:00Z")

    def test_source_time_and_container_restart(self):
        pod = workload("uid", "frontend")
        measured = measurement("uid")
        first = snapshot([pod], [measured])["container_cpu"][0]
        self.assertEqual(snapshot([pod], [measured])["container_cpu"][0], first)
        measured["containers"][1]["startTime"] = "2026-11-24T11:50:00Z"
        measured["containers"][1]["cpu"] = {"usageNanoCores": 100000, "time": "0001-01-01T00:00:00Z"}
        next_row = snapshot([pod], [measured])["container_cpu"][0]
        self.assertNotEqual(next_row["container_started_at"], first["container_started_at"])
        self.assertIsNone(next_row["cpu_observed_at"])

    def test_limit_units_and_unusable_values(self):
        for value, cores in [("200m", 0.2), ("350m", 0.35), ("1", 1.0), ("0.5", 0.5), ("2e-1", 0.2),
                             ("250000u", 0.25), ("125000000n", 0.125), (None, None), ("0", None),
                             ("-200m", None), ("200ms", None), ("NaN", None), ("inf", None)]:
            with self.subTest(value=value):
                self.assertEqual(agent.cpu_limit_cores(value), cores)


class WireContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_snapshot_post_and_independent_heartbeat_shapes(self):
        emitted = {}
        async def one_cycle(action):
            await action()
        def receive(path, payload):
            emitted[path] = json.loads(payload)
            return 200
        summary = {"node": {"nodeName": "worker"}, "pods": [measurement("frontend-uid")]}
        with patch.object(agent, "periodic", one_cycle), patch.object(agent, "read_summary", return_value=summary), \
             patch.object(agent, "read_pods", return_value=[workload("frontend-uid", "frontend")]), \
             patch.object(agent, "send", side_effect=receive), patch("builtins.print"):
            await agent.run("worker", "127.0.0.1", 0)
        heartbeat, snapshot_post = emitted["heartbeats"], emitted["resource-snapshots"]
        self.assertEqual(set(heartbeat), {"agent_id", "boot_id", "seq", "node_id", "observed_at"})
        self.assertEqual(set(snapshot_post), set(heartbeat) | {"resources", "container_cpu"})
        self.assertEqual(snapshot_post["container_cpu"][0]["cpu_cores"], 0.16)
        self.assertEqual(snapshot_post["resources"][1]["cpu_cores"], 0.9)
        self.assertEqual(heartbeat["boot_id"], snapshot_post["boot_id"])
        self.assertLess(heartbeat["seq"], snapshot_post["seq"])


if __name__ == "__main__":
    unittest.main()

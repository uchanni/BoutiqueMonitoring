"""Read authenticated kubelet Summary stats and send independent node heartbeats."""

import asyncio
from contextlib import closing
from datetime import datetime, timezone
import http.client
from itertools import count
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

APPS = frozenset(("frontend", "productcatalogservice", "recommendationservice", "adservice",
                  "cartservice", "currencyservice", "checkoutservice", "paymentservice",
                  "shippingservice", "emailservice"))
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
BASE = "http://collector.monitoring.svc:8000/api/v1/"
PERIOD = 5


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def token_headers():
    return {"Authorization": "Bearer " + (SA / "token").read_text().strip()}


def read_summary(node, ip):
    context = ssl.create_default_context(cafile=f"/var/run/kubelet-ca/{node}.crt")
    # kind's certificate authenticates the node DNS name, but Pods reach it via hostIP.
    with closing(http.client.HTTPSConnection(node, 10250, timeout=3, context=context)) as connection:
        with socket.create_connection((ip, 10250), timeout=3) as raw:
            connection.sock = context.wrap_socket(raw, server_hostname=node)
            connection.request("GET", "/stats/summary", headers=token_headers())
            with connection.getresponse() as response:
                if response.status != 200:
                    raise OSError(f"kubelet /stats/summary HTTP {response.status}")
                return json.load(response)


def read_pods(node):
    context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
    query = urlencode({"fieldSelector": "spec.nodeName=" + node,
                       "labelSelector": "app in (" + ",".join(sorted(APPS)) + ")"})
    request = Request("https://kubernetes.default.svc/api/v1/namespaces/boutique/pods?" + query,
                      headers=token_headers())
    with urlopen(request, context=context, timeout=3) as response:
        data = json.load(response)
    if data["kind"] != "PodList":
        raise ValueError("expected PodList")
    return data["items"]


def natural(value):
    return value if type(value) is int and value >= 0 else None


def delta_rate(total, previous, seconds):
    if total is None or previous is None or total < previous or seconds <= 0:
        return None
    return (total - previous) / seconds


def records(node, summary, pods, previous):
    """Build the wire records and the next rate baselines from source timestamps."""
    if summary["node"]["nodeName"] != node or not isinstance(summary["pods"], list):
        raise ValueError("invalid Summary Node or Pod list")
    by_uid = {entry["podRef"]["uid"]: entry for entry in summary["pods"]
              if entry["podRef"]["namespace"] == "boutique"}
    targets = [(None, None, None, summary["node"])]
    for pod in pods:
        meta = pod["metadata"]
        app = meta.get("labels", {}).get("app")
        if (meta["namespace"] == "boutique" and pod["spec"]["nodeName"] == node and app in APPS
                and pod.get("status", {}).get("phase") not in ("Succeeded", "Failed")):
            uid = meta["uid"]
            targets.append((uid, meta["name"], app, by_uid.get(uid, {})))

    values, raw_values, next_previous = [], [], {}
    for uid, name, app, stats in targets:
        cpu = natural((stats.get("cpu") or {}).get("usageNanoCores"))
        memory = natural((stats.get("memory") or {}).get("workingSetBytes"))
        network = stats.get("network") or {}
        rx, tx = natural(network.get("rxBytes")), natural(network.get("txBytes"))
        # The embedded InterfaceStats describes the kubelet's default interface.
        key = (uid or node, stats.get("startTime"), network.get("name"))
        source_time = network.get("time")
        timestamp = datetime.fromisoformat(source_time) if source_time else None
        rx_rate = tx_rate = None
        prior = previous.get(key)
        if timestamp is not None and timestamp.tzinfo is not None:
            if prior is not None:
                seconds = (timestamp - prior[0]).total_seconds()
                rx_rate = delta_rate(rx, prior[1], seconds)
                tx_rate = delta_rate(tx, prior[2], seconds)
            if prior is None or timestamp > prior[0]:
                next_previous[key] = (timestamp, rx, tx)
            else:
                next_previous[key] = prior
        values.append({"scope": "pod" if uid else "node", "namespace": "boutique" if uid else None,
                       "service_id": app, "pod_uid": uid, "pod_name": name,
                       "cpu_cores": cpu / 1_000_000_000 if cpu is not None else None,
                       "memory_bytes": memory, "rx_bytes": rx, "tx_bytes": tx,
                       "rx_bytes_per_second": rx_rate, "tx_bytes_per_second": tx_rate})
        raw_values.append({"pod_uid": uid, "usageNanoCores": cpu, "workingSetBytes": memory,
                           "interface": network.get("name"), "network_time": source_time,
                           "rxBytes": rx, "txBytes": tx})
    return values, raw_values, next_previous


def send(path, payload):
    with urlopen(Request(BASE + path, data=payload, headers={"Content-Type": "application/json"}),
                 timeout=2) as response:
        return response.status


async def publish(path, sample, evidence=None):
    payload = json.dumps(sample, allow_nan=False).encode()
    status = None
    for attempt in range(2):
        try:
            status = await asyncio.to_thread(send, path, payload)
            break
        except (OSError, http.client.HTTPException) as error:
            status = error.code if isinstance(error, HTTPError) else None
            logging.warning("%s seq=%d attempt=%d: %s", path, sample["seq"], attempt + 1, error)
            if status is not None and 400 <= status < 500 and status not in (408, 429):
                break
    receipt = {key: sample[key] for key in ("agent_id", "boot_id", "seq", "node_id", "observed_at")}
    receipt.update(path=path, http_status=status)
    if evidence is not None:
        receipt.update(sample=sample, kubelet_fields=evidence)
    print(json.dumps(receipt), flush=True)


async def periodic(action, period=PERIOD):
    due = time.monotonic()
    while True:
        try:
            await action()
        except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError) as error:
            logging.warning("skipped %s: %s", action.__name__, error)
        # Skip missed deadlines without bursts of catch-up observations.
        due += period
        if due <= time.monotonic():
            due += (int((time.monotonic() - due) // period) + 1) * period
        await asyncio.sleep(max(0, due - time.monotonic()))


async def run(node, ip, evidence_cycles):
    sequence = count(1)
    boot = str(uuid4())
    previous = {}
    def message():
        return {"agent_id": node, "boot_id": boot, "seq": next(sequence),
                "node_id": node, "observed_at": utc_now()}

    async def heartbeat():
        await publish("heartbeats", message(), None)

    async def snapshot():
        nonlocal previous, evidence_cycles
        summary, pods = await asyncio.gather(asyncio.to_thread(read_summary, node, ip),
                                             asyncio.to_thread(read_pods, node))
        values, raw, previous = records(node, summary, pods, previous)
        sample = message()
        sample["resources"] = values
        await publish("resource-snapshots", sample, raw if evidence_cycles > 0 else None)
        evidence_cycles = max(0, evidence_cycles - 1)

    await asyncio.gather(periodic(heartbeat), periodic(snapshot))


if __name__ == "__main__":
    asyncio.run(run(os.environ["NODE_ID"], os.environ["NODE_IP"], int(os.getenv("EVIDENCE_CYCLES", "0"))))

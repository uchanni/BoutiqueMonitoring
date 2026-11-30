"""Read authenticated kubelet Summary stats and send independent node heartbeats."""

import asyncio
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import http.client
from itertools import count
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import ssl
import time
from urllib.error import HTTPError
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


def inventory(data, observed_at):
    metadata = data["metadata"]
    version = metadata.get("resourceVersion")
    if (data.get("kind") != "PodList" or not isinstance(version, str) or not version
            or metadata.get("continue") or metadata.get("remainingItemCount", 0)
            or not isinstance(data.get("items"), list)):
        raise ValueError("expected complete versioned boutique PodList")
    rows = []
    seen = set()
    for pod in data["items"]:
        meta, spec = pod["metadata"], pod["spec"]
        uid, name = meta["uid"], meta["name"]
        if meta["namespace"] != "boutique" or not uid or not name or uid in seen:
            raise ValueError("invalid or duplicate inventory identity")
        seen.add(uid)
        app = meta.get("labels", {}).get("app")
        rows.append({"pod_uid": uid, "pod_name": name, "service_id": app if app in APPS else None,
                     "created_at": kubelet_time(meta.get("creationTimestamp")),
                     "node_id": spec.get("nodeName"), "phase": pod.get("status", {}).get("phase", "Unknown"),
                     "terminating": meta.get("deletionTimestamp") is not None,
                     "container_names": [c["name"] for c in spec["containers"]]})
    return {"namespace": "boutique", "resource_version": version, "observed_at": observed_at,
            "pods": rows}


def read_pods():
    context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
    request = Request("https://kubernetes.default.svc/api/v1/namespaces/boutique/pods",
                      headers=token_headers())
    observed_at = utc_now()
    with urlopen(request, context=context, timeout=3) as response:
        data = json.load(response)
    return data["items"], inventory(data, observed_at)


def natural(value):
    return value if type(value) is int and value >= 0 else None


def delta_rate(total, previous, seconds):
    if total is None or previous is None or total < previous or seconds <= 0:
        return None
    return (total - previous) / seconds


# Quantity values in Pod spec are normally canonical strings such as "200m" or "1".
CPU_SCALES = {"": 1, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "M": 1e6,
              "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18,
              **{unit + "i": 1024 ** power for power, unit in enumerate("KMGTPE", 1)}}
QUANTITY = re.compile(r"(\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+))([eE][+-]?[0-9]+|[a-zA-Z]*)")


def cpu_limit_cores(quantity):
    match = QUANTITY.fullmatch(str(quantity))
    if not match:
        return None
    number, suffix = match.groups()
    if suffix in CPU_SCALES:
        cores = float(Decimal(number) * Decimal(str(CPU_SCALES[suffix])))
    elif suffix[:1] in ("e", "E") and suffix[1:].lstrip("+-").isdigit():
        cores = float(number + suffix)
    else:
        return None
    return cores if math.isfinite(cores) and cores > 0 else None


def kubelet_time(value):
    """Preserve the native UTC timestamp and its precision, including cached readings."""
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.year == 1 or parsed.utcoffset() != timedelta(0):
        return None
    return value


def server_cpu(pod, stats):
    spec = next((c for c in pod["spec"].get("containers", []) if c["name"] == "server"), None)
    if spec is None:
        return None, None
    container = next((c for c in (stats.get("containers") or []) if c["name"] == "server"), {})
    cpu = container.get("cpu") or {}
    nanos = natural(cpu.get("usageNanoCores"))
    limit = (spec.get("resources") or {}).get("limits") or {}
    meta = pod["metadata"]
    row = {"namespace": meta["namespace"], "service_id": meta["labels"]["app"],
           "pod_uid": meta["uid"], "pod_name": meta["name"], "container_name": "server",
           "container_started_at": kubelet_time(container.get("startTime")),
           "cpu_observed_at": kubelet_time(cpu.get("time")),
           "cpu_cores": nanos / 1_000_000_000 if nanos is not None else None,
           "cpu_limit_cores": cpu_limit_cores(limit.get("cpu"))}
    raw = {"name": "server", "startTime": container.get("startTime"), "cpu.time": cpu.get("time"),
           "usageNanoCores": nanos, "spec.resources.limits.cpu": limit.get("cpu")}
    return row, raw


NANOSECOND = 1_000_000_000
MAX_END_AGE_NS = 20 * NANOSECOND
MAX_INTERVAL_NS = 30 * NANOSECOND
NETWORK_TIME = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(?:Z|\+00:00)")


@dataclass(frozen=True)
class NetworkReading:
    ns: int
    stamp: str
    rx: int | None
    tx: int | None
    start: str | None = None
    rx_rate: float | None = None
    tx_rate: float | None = None


def network_reading(stamp, rx, tx):
    match = NETWORK_TIME.fullmatch(stamp) if isinstance(stamp, str) else None
    if not match:
        return None
    second, fraction = match.groups()
    try:
        value = datetime.fromisoformat(second).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    if value.year == 1:
        return None
    # Convert whole seconds only; datetime and floats would truncate fractional nanoseconds.
    ns = int(value.timestamp()) * NANOSECOND + int((fraction or "").ljust(9, "0"))
    return NetworkReading(ns, second + ("." + fraction if fraction else "") + "Z", rx, tx)


def network_interval(current, prior, now_ns):
    if current is None or not 0 <= now_ns - current.ns <= MAX_END_AGE_NS:
        return None, "unavailable"
    if prior is None:
        return current, "unavailable"
    elapsed = current.ns - prior.ns
    if elapsed < 0:
        return replace(prior, start=None, rx_rate=None, tx_rate=None), "unavailable"
    if elapsed == 0:
        if (current.rx, current.tx) != (prior.rx, prior.tx):
            # Conflicting readings at one instant cannot define a baseline for that direction.
            clean = replace(current, rx=current.rx if current.rx == prior.rx else None,
                            tx=current.tx if current.tx == prior.tx else None)
            return clean, "unavailable"
        return prior, "reused" if prior.start else "unavailable"
    if elapsed <= MAX_INTERVAL_NS:
        seconds = elapsed / NANOSECOND
        rx = delta_rate(current.rx, prior.rx, seconds)
        tx = delta_rate(current.tx, prior.tx, seconds)
        if rx is not None or tx is not None:
            return replace(current, start=prior.stamp, rx_rate=rx, tx_rate=tx), "measured"
    return current, "unavailable"


def snapshot_records(node, summary, pods, previous, *, now_ns=None):
    """Build the wire records and the next rate baselines from source timestamps."""
    if summary["node"]["nodeName"] != node or not isinstance(summary["pods"], list):
        raise ValueError("invalid Summary Node or Pod list")
    by_uid = {entry["podRef"]["uid"]: entry for entry in summary["pods"]
              if entry["podRef"]["namespace"] == "boutique"}
    targets = [(None, None, None, summary["node"])]
    container_rows, container_sources = [], {}
    for pod in pods:
        meta = pod["metadata"]
        app = meta.get("labels", {}).get("app")
        if (meta["namespace"] == "boutique" and pod["spec"].get("nodeName") == node and app in APPS
                and pod.get("status", {}).get("phase") not in ("Succeeded", "Failed")):
            uid = meta["uid"]
            stats = by_uid.get(uid, {})
            targets.append((uid, meta["name"], app, stats))
            row, source = server_cpu(pod, stats)
            if row is not None:
                container_rows.append(row)
                container_sources[uid] = source

    if now_ns is None:
        now_ns = time.time_ns()
    values, raw_values, next_previous = [], [], {}
    for uid, name, app, stats in targets:
        cpu = natural((stats.get("cpu") or {}).get("usageNanoCores"))
        memory = natural((stats.get("memory") or {}).get("workingSetBytes"))
        network = stats.get("network") or {}
        rx, tx = natural(network.get("rxBytes")), natural(network.get("txBytes"))
        # The embedded InterfaceStats describes the kubelet's default interface.
        key = (uid or node, stats.get("startTime"), network.get("name"))
        source_time = network.get("time")
        current = network_reading(source_time, rx, tx) if all(key) else None
        reading, status = network_interval(current, previous.get(key), now_ns)
        if reading is not None:
            next_previous[key] = reading
        valid = status != "unavailable"
        values.append({"scope": "pod" if uid else "node", "namespace": "boutique" if uid else None,
                       "service_id": app, "pod_uid": uid, "pod_name": name,
                       "cpu_cores": cpu / 1_000_000_000 if cpu is not None else None,
                       "memory_bytes": memory, "rx_bytes": rx, "tx_bytes": tx,
                       "rx_bytes_per_second": reading.rx_rate if valid else None,
                       "tx_bytes_per_second": reading.tx_rate if valid else None,
                       "network_interval_start": reading.start if valid else None,
                       "network_interval_end": reading.stamp if valid else None,
                       "network_rate_status": status})
        raw_values.append({"pod_uid": uid, "startTime": stats.get("startTime"), "usageNanoCores": cpu, "workingSetBytes": memory,
                           "interface": network.get("name"), "network_time": source_time,
                           "rxBytes": rx, "txBytes": tx})
        if uid in container_sources:
            raw_values[-1]["server"] = container_sources[uid]
    return {"resources": values, "container_cpu": container_rows}, raw_values, next_previous


def records(node, summary, pods, previous):
    """Resource-only view used by the original rate/UID contract checks."""
    snapshot, raw, next_previous = snapshot_records(node, summary, pods, previous)
    return snapshot["resources"], raw, next_previous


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
    def message(observed_at=None):
        return {"agent_id": node, "boot_id": boot, "seq": next(sequence),
                "node_id": node, "observed_at": observed_at or utc_now()}

    async def heartbeat():
        await publish("heartbeats", message(), None)

    async def snapshot():
        nonlocal previous, evidence_cycles
        summary, (pods, pod_inventory) = await asyncio.gather(asyncio.to_thread(read_summary, node, ip),
                                             asyncio.to_thread(read_pods))
        # Collector's envelope has microsecond precision. Compare both endpoints
        # to that exact instant, even at the inclusive 20-second cache boundary.
        observed = datetime.now(timezone.utc)
        now_ns = int(observed.replace(microsecond=0).timestamp()) * NANOSECOND + observed.microsecond * 1000
        body, raw, previous = snapshot_records(node, summary, pods, previous, now_ns=now_ns)
        sample = message(observed.isoformat(timespec="microseconds"))
        sample.update(body, pod_inventory=pod_inventory)
        await publish("resource-snapshots", sample, raw if evidence_cycles > 0 else None)
        evidence_cycles = max(0, evidence_cycles - 1)

    await asyncio.gather(periodic(heartbeat), periodic(snapshot))


if __name__ == "__main__":
    asyncio.run(run(os.environ["NODE_ID"], os.environ["NODE_IP"], int(os.getenv("EVIDENCE_CYCLES", "0"))))

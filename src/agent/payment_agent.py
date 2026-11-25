"""Collect one paired payment observation per five-second UTC window."""

import asyncio
from datetime import datetime, timezone
import http.client
import json
import logging
import os
from pathlib import Path
import socket
import ssl
import time
from urllib.request import Request, urlopen
from uuid import uuid4

PERIOD = 5
SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
SLICE_URL = (
    "https://kubernetes.default.svc/apis/discovery.k8s.io/v1/"
    "namespaces/boutique/endpointslices?labelSelector=kubernetes.io%2Fservice-name%3Dpaymentservice"
)
COLLECTOR_URL = "http://collector.monitoring.svc:8000/api/v1/payment-samples"
PAYMENT_HOST = "paymentservice.boutique.svc"
PAYMENT_PORT = 50051


def ready_count(document):
    # Slice updates can temporarily list a Pod twice. Count each Pod once.
    ready = set()
    if document["kind"] != "EndpointSliceList":
        raise ValueError("expected EndpointSliceList")
    for item in document["items"]:
        # The Kubernetes controller serializes a valid empty Slice as endpoints: null.
        endpoints = item["endpoints"]
        if endpoints is None:
            continue
        for endpoint in endpoints:
            condition = endpoint.get("conditions", {}).get("ready")
            if condition is None:
                raise ValueError("endpoint readiness unknown")
            if condition:
                uid = endpoint.get("targetRef", {}).get("uid")
                ready.add(uid or tuple(sorted(endpoint["addresses"])))
    return len(ready)


def read_slice_list(url):
    request = Request(url, headers={"Authorization": "Bearer " + (SA / "token").read_text().strip()})
    context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
    with urlopen(request, context=context, timeout=1) as response:
        return json.load(response)


def read_endpoints():
    try:
        return ready_count(read_slice_list(SLICE_URL))
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError) as error:
        logging.warning("EndpointSlice read failed: %s", error)
        return None


async def resolve_address(host, port, deadline):
    loop = asyncio.get_running_loop()
    try:
        lookup_timeout = 1 if deadline is None else max(0, deadline - loop.time())
        addresses = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM),
                                           timeout=lookup_timeout)
    except OSError as error:
        logging.warning("%s DNS lookup failed: %s", host, error)
        return None
    return addresses[0] if addresses else None


async def probe(*, deadline=None, host=PAYMENT_HOST, port=PAYMENT_PORT):
    loop = asyncio.get_running_loop()
    resolved = await resolve_address(host, port, deadline)
    if resolved is None:
        return "unknown", None
    family, socktype, protocol, _, address = resolved
    with socket.socket(family, socktype, protocol) as connection:
        connection.setblocking(False)
        started = time.monotonic()
        try:
            remaining = 1 if deadline is None else max(0, deadline - loop.time())
            await asyncio.wait_for(loop.sock_connect(connection, address), timeout=remaining)
        except TimeoutError:
            return "timeout", None
        except OSError:
            return "error", None
        latency_ms = (time.monotonic() - started) * 1000
        return "success", latency_ms


def publish(sample, collector_url=COLLECTOR_URL):
    payload = json.dumps(sample).encode()
    request = Request(collector_url, data=payload, headers={"Content-Type": "application/json"})
    # A lost acknowledgement must not produce a different (agent_id, boot_id, seq).
    for attempt in range(2):
        try:
            with urlopen(request, timeout=1):
                return True
        except (OSError, http.client.HTTPException) as error:
            logging.warning("POST attempt %s, seq %s: %s", attempt + 1, sample["seq"], error)
    return False


async def observation_slots():
    # Start at the next window. If collection runs long, skip elapsed windows.
    first_slot = int(time.time() // PERIOD) + 1
    slot = first_slot
    while True:
        await asyncio.sleep(max(0, slot * PERIOD - time.time()))
        now = time.time()
        slot = max(slot, int(now // PERIOD))
        observed_at = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds")
        yield slot - first_slot + 1, observed_at
        slot = max(slot + 1, int(time.time() // PERIOD) + 1)


async def main():
    boot_id = str(uuid4())
    agent_id = os.environ["AGENT_ID"]
    source_id = os.getenv("SOURCE_ID", "payment-probe")
    async for seq, observed_at in observation_slots():
        ready, (result, latency) = await asyncio.gather(asyncio.to_thread(read_endpoints), probe())
        sample = {
            "agent_id": agent_id,
            "boot_id": boot_id,
            "seq": seq,
            "source_id": source_id,
            "observed_at": observed_at,
            "ready_endpoints": ready,
            "probe_result": result,
            "latency_ms": round(latency, 3) if latency is not None else None,
        }
        delivered = publish(sample)
        print(json.dumps({"delivered": delivered, "sample": sample}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())

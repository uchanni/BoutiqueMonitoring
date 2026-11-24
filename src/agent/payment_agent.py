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


def read_endpoints():
    try:
        request = Request(SLICE_URL, headers={"Authorization": "Bearer " + (SA / "token").read_text().strip()})
        context = ssl.create_default_context(cafile=str(SA / "ca.crt"))
        with urlopen(request, context=context, timeout=1) as response:
            return ready_count(json.load(response))
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError) as error:
        logging.warning("EndpointSlice read failed: %s", error)
        return None


async def probe():
    loop = asyncio.get_running_loop()
    try:
        addresses = await asyncio.wait_for(
            loop.getaddrinfo(PAYMENT_HOST, 50051, type=socket.SOCK_STREAM), timeout=1
        )
    except OSError as error:
        logging.warning("payment DNS lookup failed: %s", error)
        return "unknown", None
    if not addresses:
        return "unknown", None
    family, socktype, protocol, _, address = addresses[0]
    with socket.socket(family, socktype, protocol) as connection:
        connection.setblocking(False)
        started = time.monotonic()
        try:
            await asyncio.wait_for(loop.sock_connect(connection, address), timeout=1)
        except TimeoutError:
            return "timeout", None
        except OSError:
            return "error", None
        return "success", round((time.monotonic() - started) * 1000, 3)


def publish(sample):
    payload = json.dumps(sample).encode()
    request = Request(COLLECTOR_URL, data=payload, headers={"Content-Type": "application/json"})
    # A lost acknowledgement must not produce a different (agent_id, boot_id, seq).
    for attempt in range(2):
        try:
            with urlopen(request, timeout=1):
                return True
        except (OSError, http.client.HTTPException) as error:
            logging.warning("POST attempt %s, seq %s: %s", attempt + 1, sample["seq"], error)
    return False


async def main():
    boot_id = str(uuid4())
    agent_id = os.environ["AGENT_ID"]
    source_id = os.getenv("SOURCE_ID", "payment-probe")
    # Start at the next window. If collection runs long, skip elapsed windows.
    first_slot = int(time.time() // PERIOD) + 1
    slot = first_slot
    while True:
        await asyncio.sleep(max(0, slot * PERIOD - time.time()))
        now = time.time()
        slot = max(slot, int(now // PERIOD))
        observed_at = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="milliseconds")
        ready, (result, latency) = await asyncio.gather(asyncio.to_thread(read_endpoints), probe())
        sample = {
            "agent_id": agent_id,
            "boot_id": boot_id,
            "seq": slot - first_slot + 1,
            "source_id": source_id,
            "observed_at": observed_at,
            "ready_endpoints": ready,
            "probe_result": result,
            "latency_ms": latency,
        }
        delivered = publish(sample)
        print(json.dumps({"delivered": delivered, "sample": sample}), flush=True)
        slot = max(slot + 1, int(time.time() // PERIOD) + 1)


if __name__ == "__main__":
    asyncio.run(main())

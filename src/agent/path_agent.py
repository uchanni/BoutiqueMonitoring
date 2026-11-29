"""Measure checkout and independent control TCP paths to Boutique Services."""

import asyncio
import json
import os
from uuid import uuid4

from src.agent.payment_agent import observation_slots, probe, publish

COLLECTOR_URL = "http://collector.monitoring.svc:8000/api/v1/path-samples"


DESTINATIONS = {
    "checkoutservice": ("paymentservice", "shippingservice"),
    "payment-probe": ("paymentservice",),
}


async def measure(source_id, pod_uid, boot_id, seq, observed_at, destination, deadline):
    port = 50051
    result, latency = await probe(host=f"{destination}.boutique.svc", port=port, deadline=deadline)
    sample = {
        "agent_id": f"{source_id}/{pod_uid}",
        "boot_id": boot_id,
        "seq": seq,
        "source_id": source_id,
        "source_pod_uid": pod_uid,
        "destination_id": destination,
        "port": port,
        "method": "tcp_connect",
        "observed_at": observed_at,
        "result": result,
        "latency_ms": latency,
    }
    delivered = await asyncio.to_thread(publish, sample, COLLECTOR_URL)
    print(json.dumps({"delivered": delivered, "sample": sample}), flush=True)


async def run(source_id, pod_uid):
    if source_id not in DESTINATIONS or not pod_uid:
        raise ValueError("expected a designated path source and its Pod UID")
    destinations = DESTINATIONS[source_id]
    boot_id = str(uuid4())
    async for slot, observed_at in observation_slots():
        deadline = asyncio.get_running_loop().time() + 1
        first_seq = (slot - 1) * len(destinations) + 1
        await asyncio.gather(*(
            measure(source_id, pod_uid, boot_id, first_seq + i, observed_at, destination, deadline)
            for i, destination in enumerate(destinations)
        ))


if __name__ == "__main__":
    asyncio.run(run(os.environ["SOURCE_ID"], os.environ["POD_UID"]))

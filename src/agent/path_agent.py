"""Measure the checkout or independent control path to the payment Service."""

import asyncio
import json
import os
from uuid import uuid4

from src.agent.payment_agent import PAYMENT_PORT, observation_slots, probe, publish

COLLECTOR_URL = "http://collector.monitoring.svc:8000/api/v1/path-samples"


async def run(source_id, pod_uid):
    if source_id not in ("checkoutservice", "payment-probe") or not pod_uid:
        raise ValueError("expected a designated path source and its Pod UID")
    boot_id = str(uuid4())
    async for seq, observed_at in observation_slots():
        result, latency = await probe(deadline=asyncio.get_running_loop().time() + 1)
        sample = {
            "agent_id": f"{source_id}/{pod_uid}",
            "boot_id": boot_id,
            "seq": seq,
            "source_id": source_id,
            "source_pod_uid": pod_uid,
            "destination_id": "paymentservice",
            "port": PAYMENT_PORT,
            "method": "tcp_connect",
            "observed_at": observed_at,
            "result": result,
            "latency_ms": latency,
        }
        delivered = await asyncio.to_thread(publish, sample, COLLECTOR_URL)
        print(json.dumps({"delivered": delivered, "sample": sample}), flush=True)


if __name__ == "__main__":
    asyncio.run(run(os.environ["SOURCE_ID"], os.environ["POD_UID"]))

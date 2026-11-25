"""Availability observations for the ten Online Boutique service endpoints."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import logging
import os
from uuid import uuid4

if __package__:
    from . import payment_agent
    from .service_catalog import SERVICES
else:
    import payment_agent
    from service_catalog import SERVICES

SLICE_LIST = "https://kubernetes.default.svc/apis/discovery.k8s.io/v1/namespaces/boutique/endpointslices"
SERVICE_URL = "http://collector.monitoring.svc:8000/api/v1/service-samples"


def read_ready_counts():
    groups = {service: [] for service in SERVICES}
    try:
        listing = payment_agent.read_slice_list(SLICE_LIST)
        if listing["kind"] != "EndpointSliceList" or not isinstance(listing["items"], list):
            raise ValueError("expected EndpointSliceList")
        if listing.get("metadata", {}).get("continue"):
            raise ValueError("incomplete EndpointSlice list")
        for item in listing["items"]:
            service = item["metadata"].get("labels", {}).get("kubernetes.io/service-name")
            if service in groups:
                groups[service].append(item)
    except (OSError, http.client.HTTPException, AttributeError, KeyError, TypeError, ValueError) as error:
        logging.warning("EndpointSlice list failed: %s", error)
        return dict.fromkeys(SERVICES)

    counts = {}
    for service, items in groups.items():
        try:
            counts[service] = payment_agent.ready_count({"kind": "EndpointSliceList", "items": items})
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            logging.warning("%s EndpointSlice readiness missing: %s", service, error)
            counts[service] = None
    return counts


async def http_health(host, port, deadline):
    resolved = await payment_agent.resolve_address(host, port, deadline)
    if resolved is None:
        return "unknown", None
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        async with asyncio.timeout_at(deadline):
            reader, writer = await asyncio.open_connection(resolved[4][0], port, family=resolved[0])
            try:
                writer.write(f"GET /_healthz HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
                await writer.drain()
                headers = await reader.readuntil(b"\r\n\r\n")
                status = headers.split(b"\r\n", 1)[0].split()
                if (len(status) < 2 or status[0] not in (b"HTTP/1.0", b"HTTP/1.1")
                        or len(status[1]) != 3 or not status[1].isdigit() or not 200 <= int(status[1]) < 300):
                    return "error", None
                return "success", (loop.time() - started) * 1000
            finally:
                writer.close()
    except TimeoutError:
        return "timeout", None
    except (OSError, EOFError, asyncio.LimitOverrunError):
        return "error", None


async def check(service):
    method, port = SERVICES[service]
    host = service + ".boutique.svc"
    deadline = asyncio.get_running_loop().time() + 1
    try:
        if method == "http":
            return await http_health(host, port, deadline)
        return await payment_agent.probe(host=host, port=port, deadline=deadline)
    except OSError as error:
        # For example, failing to allocate a local socket is an incomplete observation.
        logging.warning("%s probe unavailable: %s", service, error)
        return "unknown", None


async def ready_this_tick():
    try:
        return await asyncio.wait_for(asyncio.to_thread(read_ready_counts), timeout=1)
    except TimeoutError:
        logging.warning("EndpointSlice read missed this tick")
        return dict.fromkeys(SERVICES)


async def run_tick(agent_id, boot_id, source_id, slot, observed_at):
    counts, *results = await asyncio.gather(ready_this_tick(),
                                            *(check(service) for service in SERVICES))

    async def deliver(index, service, result, latency):
        sample = {"agent_id": agent_id, "boot_id": boot_id, "seq": (slot - 1) * len(SERVICES) + index + 1,
                  "source_id": source_id, "observed_at": observed_at, "ready_endpoints": counts[service],
                  "probe_result": result, "latency_ms": round(latency, 3) if latency is not None else None}
        url = payment_agent.COLLECTOR_URL
        if service != "paymentservice":
            sample["service_id"] = service
            url = SERVICE_URL
        delivered = await asyncio.to_thread(payment_agent.publish, sample, url)
        print(json.dumps({"service_id": service, "delivered": delivered, "sample": sample}), flush=True)

    await asyncio.gather(*(deliver(i, service, *result) for i, (service, result) in enumerate(zip(SERVICES, results))))


async def main():
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=len(SERVICES) + 1))
    boot_id = str(uuid4())
    agent_id = os.environ["AGENT_ID"]
    source_id = os.getenv("SOURCE_ID", "payment-probe")
    async for slot, observed_at in payment_agent.observation_slots():
        await run_tick(agent_id, boot_id, source_id, slot, observed_at)


if __name__ == "__main__":
    asyncio.run(main())

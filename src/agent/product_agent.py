"""Read one real Online Boutique product page from the monitoring namespace."""
import asyncio
from datetime import datetime, timezone
from html.parser import HTMLParser
import http.client
import json
import os
import time
from uuid import uuid4

from src.agent.payment_agent import observation_slots, publish

PRODUCT_ID = "OLJCESPC7Z"
PRODUCT_PATH = "/product/" + PRODUCT_ID
FRONTEND_HOST = "frontend.boutique.svc"
COLLECTOR_URL = "http://collector.monitoring.svc:8000/api/v1/product-samples"
SOURCE_ID = "product-probe"
BODY_LIMIT = 256 * 1024
TIMEOUT_SECONDS = 7


class ProductForm(HTMLParser):
    """Look for the product selected by the page's add-to-cart form."""
    def __init__(self):
        super().__init__()
        self.verified = False

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            fields = dict(attrs)
            if ((fields.get("type") or "").lower() == "hidden" and
                    fields.get("name") == "product_id" and fields.get("value") == PRODUCT_ID):
                self.verified = True


def classify(status, body):
    if status != 200:
        reason = f"HTTP {status}"
        if b"could not retrieve cart" in body.lower():
            reason = "could not retrieve cart"
        return "http_error", reason
    if len(body) > BODY_LIMIT:
        return "invalid_body", "product page exceeds size limit"
    form = ProductForm()
    try:
        form.feed(body.decode("utf-8", errors="replace"))
        form.close()
    except AssertionError:  # HTMLParser rejects malformed marked sections.
        return "invalid_body", "product form missing"
    if form.verified:
        return "success", None
    return "invalid_body", "product form missing"


def observe():
    observed_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    started = time.monotonic()
    connection = http.client.HTTPConnection(FRONTEND_HOST, timeout=TIMEOUT_SECONDS)
    status = None
    try:
        connection.request("GET", PRODUCT_PATH, headers={
            "User-Agent": "boutique-product-probe/1",
            "Cache-Control": "no-cache",
            "Connection": "close",
        })
        with connection.getresponse() as response:
            status = response.status
            body = response.read(BODY_LIMIT + 1)
            if status == 200 and len(body) <= BODY_LIMIT and response.length:
                # A bounded HTTPResponse.read may return early on a truncated body.
                raise http.client.IncompleteRead(body, response.length)
            result, reason = classify(status, body)
    except (TimeoutError, OSError, http.client.HTTPException) as error:
        if status is not None and status != 200:
            result, reason = "http_error", f"HTTP {status}"
        elif isinstance(error, TimeoutError):
            result, reason = "timeout", "request timeout"
        else:
            result, reason = "transport_error", "connection error"
    finally:
        connection.close()
    return {
        "product_id": PRODUCT_ID,
        "observed_at": observed_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        "duration_ms": round((time.monotonic() - started) * 1000, 3),
        "http_status": status,
        "body_verified": result == "success",
        "result": result,
        "reason": reason,
    }


async def run(pod_uid):
    if not pod_uid:
        raise ValueError("product-probe requires a Pod UID")
    boot_id = str(uuid4())
    async for seq, _ in observation_slots():
        measurement = await asyncio.to_thread(observe)
        sample = dict(agent_id=f"{SOURCE_ID}/{pod_uid}", boot_id=boot_id, source_id=SOURCE_ID,
                      seq=seq, **measurement)
        delivered = await asyncio.to_thread(publish, sample, COLLECTOR_URL)
        print(json.dumps({"delivered": delivered, "sample": sample}), flush=True)


if __name__ == "__main__":
    asyncio.run(run(os.environ["POD_UID"]))

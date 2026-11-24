"""Place one demo order through a loopback port-forward and print its receipt."""

import argparse
from datetime import datetime, timezone
from http.cookiejar import CookieJar
import json
import re
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    base_url = f"http://127.0.0.1:{args.port}"
    client = build_opener(HTTPCookieProcessor(CookieJar()))
    statuses = {}

    def visit(path, data=None):
        body = urlencode(data).encode() if data is not None else None
        with client.open(base_url + path, data=body, timeout=20) as response:
            statuses[path] = response.status
            return response.read().decode()

    product = "OLJCESPC7Z"
    visit("/")
    visit("/product/" + product)
    visit("/cart", {"product_id": product, "quantity": 1})
    started = datetime.now(timezone.utc)
    receipt = visit("/cart/checkout", {
        "email": "buyer@example.test", "street_address": "1 Test St",
        "zip_code": "94043", "city": "Mountain View", "state": "CA", "country": "US",
        "credit_card_number": "4111111111111111", "credit_card_expiration_month": 12,
        "credit_card_expiration_year": started.year + 1, "credit_card_cvv": "123",
    })
    match = re.search(r'Confirmation #\s*</div>\s*<div[^>]*>\s*([^<\s]+)\s*</div>', receipt)
    if "Your order is complete!" not in receipt or not match:
        raise SystemExit("Checkout response did not contain a completed order and confirmation ID")
    print(json.dumps({
        "checkout_started_at": started.isoformat(),
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "product_id": product, "quantity": 1, "http_status": statuses,
        "order_id": match.group(1),
    }, indent=2))


if __name__ == "__main__":
    main()

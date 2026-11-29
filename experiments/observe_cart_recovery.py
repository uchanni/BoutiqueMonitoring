"""Exercise checkout in isolated cookie sessions while observing the replaced cart Pod."""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
from http.cookiejar import CookieJar
from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.normal_order import place_order


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def pod_snapshot(args):
    cmd = ["kubectl", "--kubeconfig", args.kubeconfig, "--context", "e5-boutique", "-n", "boutique",
           "get", "pods", "-l", "app=cartservice", "-o", "json"]
    items = json.loads(subprocess.check_output(cmd, timeout=12))["items"]
    result = []
    for p in items:
        spec = next(c for c in p["spec"]["containers"] if c["name"] == "server")
        state = next((c for c in p["status"].get("containerStatuses", []) if c["name"] == "server"), {})
        result.append(dict(uid=p["metadata"]["uid"], name=p["metadata"]["name"], node=p["spec"].get("nodeName"),
                           ready=any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions",[])),
                           terminating=bool(p["metadata"].get("deletionTimestamp")), resources=spec["resources"],
                           restarts=state.get("restartCount"), container_id=state.get("containerID"),
                           last_state=state.get("lastState"), state=state.get("state")))
    return result


def one_order(port, excerpts=False):
    jar = CookieJar()
    client = build_opener(HTTPCookieProcessor(jar))
    out = dict(at=now(), requests=[], ok=False)

    def fetch(url, data=None, timeout=20):
        path = urlsplit(url).path
        rec = dict(at=now(), path=path)
        out["requests"].append(rec)
        try:
            with client.open(url, data=data, timeout=timeout) as r:
                raw = r.read()
                rec.update(status=r.status, final_path=urlsplit(r.url).path, sha256=sha256(raw).hexdigest())
        except HTTPError as e:
            raw = e.read().decode(errors="replace")
            rec.update(status=e.code, detail=unescape(next(iter(re.findall(r"rpc error:[^<]+", raw)),e.reason)))
            raise
        html = raw.decode()
        session, = [c for c in jar if c.name == "shop_session-id"]
        rec["session_sha256"] = sha256(session.value.encode()).hexdigest()
        if path.startswith("/product/"):
            title = re.search(r"<h2>\s*([^<]+?)\s*</h2>", html)
            sku = re.search(r'name="product_id"\s+value="([^"]+)"', html)
            if not title or not sku:
                raise ValueError("Product detail title or add-to-cart SKU missing")
            out["product"] = dict(name=unescape(title[1]), sku=sku[1])
            if excerpts:
                out["product_html"] = [title[0], sku[0]]
        if path == "/cart":
            rows = re.findall(r'<div class="row cart-summary-item-row">(.*?)(?=<div class="row cart-summary-(?:item-row"|shipping-row"))', html, re.S)
            row, = rows
            if excerpts:
                out["cart_item_html"] = row.strip()
            title = re.search(r"<h4>\s*([^<]+?)\s*</h4>", row)
            sku = re.search(r"SKU #(\w+)", row)
            quantity = re.search(r"Quantity:\s*(\d+)",row)
            if not all([title,sku,quantity]):
                raise ValueError("Checkout cart row missing product fields")
            out["cart"] = dict(name=unescape(title[1]), sku=sku[1], quantity=int(quantity[1]))
            if (sku[1] != "OLJCESPC7Z" or out["product"] != dict(name=out["cart"]["name"],sku=sku[1])
                    or out["cart"]["quantity"] != 1 or '/product/'+sku[1] not in row):
                raise ValueError("Cart item differs from product page")
        if excerpts and path == "/cart/checkout":
            out["confirmation_html"] = re.search(r"Confirmation #\s*</div>\s*<div[^>]*>\s*[^<]+</div>", html)[0]
        response = BytesIO(raw)
        response.status = rec["status"]
        return response

    try:
        receipt = place_order(port, fetch)
        if len({r["session_sha256"] for r in out["requests"]}) != 1:
            raise ValueError("Session changed within the order")
        out.update(ok=True, receipt=receipt)
    except (Exception,SystemExit) as e:
        out.update(error=f"{type(e).__name__}: {e}")
    out["finished_at"] = now()
    return out


def main(args):
    out = args.out
    if args.example:
        order = one_order(args.port, excerpts=True)
        with (out/"one-order.json").open("x") as f:
            json.dump(order, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if not order["ok"]:
            raise SystemExit(order["error"])
        return
    old, = json.loads((out/"initial-pod.json").read_text())["items"]
    initial = old["metadata"]["uid"]
    deadline = time.monotonic()+args.wait
    while time.monotonic()<deadline:
        pods = pod_snapshot(args)
        if len(pods)==1 and pods[0]["uid"]!=initial and pods[0]["ready"] and not pods[0]["terminating"]:
            break
        time.sleep(4)
    else:
        raise SystemExit("Replacement cart Pod not ready before deadline")
    start = time.monotonic()
    with (out/"orders.jsonl").open("x",buffering=1) as file:
        for slot in range(args.minutes*60//args.interval+1):
            time.sleep(max(0,start + slot*args.interval-time.monotonic()))
            pods = pod_snapshot(args)
            order = one_order(args.port)
            row=dict(slot=slot, pods=pods, order=order)
            print(json.dumps(row,ensure_ascii=False),file=file)
            print(slot,order["ok"],order.get("error") or order["receipt"]["order_id"],flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--kubeconfig",required=True)
    parser.add_argument("--example", action="store_true", help="Save one separate order with response excerpts")
    parser.add_argument("--port",type=int,required=True)
    parser.add_argument("--minutes",type=int,default=12)
    parser.add_argument("--interval",type=int,default=30)
    parser.add_argument("--wait",type=int,default=1800)
    main(parser.parse_args())

"""Audit a completed 12-minute cart recovery run without accessing the cluster."""
from datetime import datetime
import json
from pathlib import Path
import sys


def verify(folder):
    rows = [json.loads(line) for line in (folder / "orders.jsonl").read_text().splitlines()]
    assert [r["slot"] for r in rows] == list(range(25)), "Expected 25 distinct scheduled observations"
    orders = [r["order"] for r in rows]
    starts = [datetime.fromisoformat(o["at"]) for o in orders]
    ends = [datetime.fromisoformat(o["finished_at"]) for o in orders]
    intervals = [(a-b).total_seconds() for a,b in zip(starts[1:], starts)]
    elapsed = (ends[-1]-starts[0]).total_seconds()
    assert 719 <= elapsed and all(25 <= gap <= 35 for gap in intervals), "Incomplete observation window"
    old, = json.loads((folder / "initial-pod.json").read_text())["items"]
    old_server = next(c for c in old["status"]["containerStatuses"] if c["name"]=="server")
    old_limit = next(c for c in old["spec"]["containers"] if c["name"]=="server")["resources"]["limits"]["memory"]
    assert old_limit == "128Mi" and old_server["lastState"]["terminated"]["reason"] == "OOMKilled"
    before = (folder / "initial-http.txt").read_text()
    assert "HTTP 500" in before and ":7070: connect: connection refused" in before
    sessions, receipts, uids, containers = set(), set(), set(), set()
    paths = ["/", "/product/OLJCESPC7Z", "/cart", "/cart/checkout"]
    for r,o in zip(rows,orders):
        p, = r["pods"]
        assert p["uid"] != old["metadata"]["uid"]
        uids.add(p["uid"])
        containers.add(p["container_id"])
        assert p["resources"]["limits"]["memory"] == "256Mi" and p["resources"]["requests"]["memory"] == "128Mi"
        assert p["ready"] and not p["terminating"] and p["restarts"] == 0
        assert o["ok"] and [s["path"] for s in o["requests"]] == paths
        assert all(s["status"] == 200 and len(s["sha256"]) == 64 for s in o["requests"])
        session, = {s["session_sha256"] for s in o["requests"]}
        sessions.add(session)
        assert o["product"] == {"sku":"OLJCESPC7Z","name":"Sunglasses"}
        assert o["cart"] == {**o["product"],"quantity":1}
        receipt = o["receipt"]
        assert receipt["order_id"] and receipt["product_id"] == o["cart"]["sku"] and receipt["quantity"] == 1
        assert receipt["http_status"] == dict.fromkeys(paths,200)
        receipts.add(receipt["order_id"])
    assert len(uids)==len(containers)==1
    assert len(sessions)==len(receipts)==len(rows)
    example = json.loads((folder/"one-order.json").read_text())
    assert example["ok"] and example["product"] == orders[0]["product"] and example["cart"] == orders[0]["cart"]
    confirmation = example["receipt"]["order_id"]
    assert confirmation not in receipts and confirmation in example["confirmation_html"]
    assert "<h2>Sunglasses</h2>" in example["product_html"]
    assert all(fragment in example["cart_item_html"] for fragment in
               ("SKU #OLJCESPC7Z", "Quantity: 1", "<h4>Sunglasses</h4>", '/product/OLJCESPC7Z'))
    return dict(verified=True, separate_html_example_order=confirmation, first=orders[0]["at"], last=orders[-1]["finished_at"],
                elapsed_seconds=round(elapsed,3), max_start_gap_seconds=max(intervals), journeys=len(rows),
                confirmed_orders=len(receipts), distinct_sessions=len(sessions), http_500=0,
                old_node=old["spec"]["nodeName"], node=p["node"], pod_uid=p["uid"], restarts=0)


if __name__ == "__main__":
    print(json.dumps(verify(Path(sys.argv[1])),indent=2))

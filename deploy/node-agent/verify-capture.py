"""Recalculate the bounded, live evidence in the sibling live/ folder."""
from datetime import datetime
import json
from pathlib import Path

data_dir = Path(__file__).resolve().parent / "live"
receipts = [json.loads(line) for line in (data_dir / "accepted.jsonl").read_text().splitlines()]
history = json.loads((data_dir / "history.json").read_text())["resources"]
history_by_key = {(row["node_id"], datetime.fromisoformat(row["observed_at"]), row["pod_uid"]): row
                  for row in history}
expected_apps = {"frontend", "productcatalogservice", "recommendationservice", "adservice", "cartservice",
                 "currencyservice", "checkoutservice", "paymentservice", "shippingservice", "emailservice"}
counters = {}
assert len({(r["agent_id"], r["boot_id"], r["seq"]) for r in receipts}) == len(receipts)
assert all(r["http_status"] == 200 for r in receipts)
for receipt in receipts:
    if receipt["path"] == "heartbeats":
        continue
    sample = receipt["sample"]
    assert {r["service_id"] for r in sample["resources"] if r["scope"] == "pod"} == expected_apps
    sources = {item["pod_uid"]: item for item in receipt["kubelet_fields"]}
    for wire in sample["resources"]:
        uid = wire["pod_uid"]
        source = sources[uid]
        stored = history_by_key.pop((sample["node_id"], datetime.fromisoformat(sample["observed_at"]), uid))
        assert all(stored[key] == wire[key] for key in wire)
        assert wire["cpu_cores"] == source["usageNanoCores"] / 1e9
        assert wire["memory_bytes"] == source["workingSetBytes"]
        measured = datetime.fromisoformat(source["network_time"])
        for direction in ("rx", "tx"):
            value = source[direction + "Bytes"]
            assert wire[direction + "_bytes"] == value
            key = (uid, source["interface"], direction)
            prior = counters.get(key)
            expected = None
            if prior and measured > prior[0] and value >= prior[1]:
                expected = (value - prior[1]) / (measured - prior[0]).total_seconds()
            assert wire[direction + "_bytes_per_second"] == expected
            if not prior or measured > prior[0]:
                counters[key] = measured, value
assert not history_by_key
print(f"{len(receipts)} accepted POSTs, {len(history)} matching stored resource rows")

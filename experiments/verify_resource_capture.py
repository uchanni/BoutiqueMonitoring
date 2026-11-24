"""Recalculate resources-live-01 from its saved Kubernetes, Agent and API responses."""
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "evidence/experiments/resources-live-01"
SERVICES = set("frontend productcatalogservice recommendationservice adservice cartservice "
               "currencyservice checkoutservice paymentservice shippingservice emailservice".split())


def read(filename):
    return json.loads((ROOT / filename).read_text())


def instant(timestamp):
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00"))


def main():
    inventory = read("inventory.json")
    assert len(inventory["nodes"]) == 1
    node = inventory["nodes"][0]
    pods = {p["pod_uid"]: p for p in inventory["pods"]}
    assert len(pods) == 10 and {p["service_id"] for p in pods.values()} == SERVICES
    targets = {None, *pods}
    queries = read("history.json")
    all_rows = queries["all"]["response"]["resources"]
    for query in queries.values():
        rows, f = query["response"]["resources"], query["filters"]
        dates = [instant(r["observed_at"]) for r in rows]
        assert dates == sorted(dates) and all(instant(f["start"]) <= t < instant(f["end"]) for t in dates)
        for r in rows:
            assert r["node_id"] == f["node_id"] == node
            if r["scope"] == "pod":
                k = pods[r["pod_uid"]]
                assert r["namespace"] == "boutique" and r["pod_name"] == k["pod_name"]
                assert r["service_id"] == k["service_id"]
            for key in ("pod_uid", "service_id"):
                assert key not in f or f[key] == r[key]

    live = read("latest-observations.json")
    beats = []
    for frame in live:
        n, = frame["response"]["nodes"]
        assert n["status"] == "HEALTHY" and n["node_id"] == node
        beats.append(instant(n["last_heartbeat_at"]))
        assert {r["pod_uid"] for r in frame["response"]["resources"]} == targets
    assert beats[-1] > beats[0]

    for uid in targets:
        assert any(r["pod_uid"] == uid and r["rx_bytes_per_second"] is not None
                   and r["tx_bytes_per_second"] is not None for r in all_rows)
    direct_matches = 0
    for frame in read("kubelet-observations.json"):
        for uid, native in {None: frame["node"], **frame["pods"]}.items():
            source = (native["cpu"]["usageNanoCores"] / 1e9, native["memory"]["workingSetBytes"],
                      native["network"]["rxBytes"], native["network"]["txBytes"])
            assert any(r["pod_uid"] == uid and
                       (r["cpu_cores"], r["memory_bytes"], r["rx_bytes"], r["tx_bytes"]) == source for r in all_rows)
            direct_matches += 1
    receipts = read("agent-source.json")
    index = {(instant(r["observed_at"]), r["pod_uid"]): r for r in queries["agent_window"]["response"]["resources"]}
    prior = {}
    counts = Counter()
    for m in receipts:
        if m["path"] != "resource-snapshots":
            continue
        for native in m["kubelet_fields"]:
            uid = native["pod_uid"]
            r, = [a for a in m["sample"]["resources"] if a["pod_uid"] == uid]
            assert r["cpu_cores"] == native["usageNanoCores"]/1e9
            assert r["memory_bytes"] == native["workingSetBytes"]
            if m["http_status"] == 200:
                saved = index[instant(m["observed_at"]), uid]
                assert all(saved[k] == v for k, v in r.items())
                counts["stored_rows_checked"] += 1
            for direction in ("rx", "tx"):
                key = uid, direction
                now = instant(native["network_time"])
                count = native[direction+"Bytes"]
                assert count == r[direction+"_bytes"]
                expected = None
                if key in prior:
                    before, old_count = prior[key]
                    if now > before and count >= old_count:
                        expected = (count-old_count)/(now-before).total_seconds()
                assert expected == r[direction+"_bytes_per_second"], (uid, direction, m["seq"])
                counts["rates_null" if expected is None else "rates_numeric"] += 1
                if key not in prior or now > prior[key][0]:
                    prior[key] = now, count
    before = read("payment-before.json")
    after = read("payment-after.json")
    assert before["status"] == after["status"] == "UP" and before["events"] == after["events"]
    assert instant(after["last_observed_at"]) > instant(before["last_observed_at"])
    post = read("post-rollout.json")
    assert post["node_agent_heartbeat"]["boot_id"] != receipts[0]["sample"]["boot_id"]
    persisted, = post["first_boot_history"]["resources"]
    assert persisted == index[instant(persisted["observed_at"]), persisted["pod_uid"]]
    assert post["latest"]["nodes"][0]["status"] == "HEALTHY"
    print(f"1 node, {len(pods)} mapped service UIDs, {len(all_rows)} history rows, "
          f"{direct_matches} direct kubelet matches, {dict(counts)}")


if __name__ == "__main__":
    main()

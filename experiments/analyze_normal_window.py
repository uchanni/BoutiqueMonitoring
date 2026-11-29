"""Recompute coverage, heartbeat silence and contemporaneous storefront/dashboard observations."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from math import ceil
from pathlib import Path
from statistics import median


def epoch(stamp):
    value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if value.utcoffset() is None:
        raise ValueError(f"Timezone missing from {stamp!r}")
    return value.timestamp()


def iso(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def stats(numbers):
    items = sorted(numbers)
    if not items:
        return {"n": 0, "min": None, "median": None, "p95": None, "max": None}
    return {"n": len(items), "min": round(items[0], 3), "median": round(median(items), 3),
            "p95": round(items[ceil(0.95 * len(items))-1], 3), "max": round(items[-1], 3)}


def timing(rows):
    return stats(1000 * (epoch(r["received_at"]) - epoch(r["observed_at"])) for r in rows)


def duplicate_keys(rows):
    counts = Counter((r["agent_id"], r["boot_id"], r["seq"]) for r in rows)
    return sum(n - 1 for n in counts.values())


def coverage(rows, start, end, period):
    """Service probes share absolute UTC slots. Count each slot once, including late uploads."""
    selected = [r for r in rows if start <= epoch(r["observed_at"]) < end]
    slots = Counter(r["slot"] for r in selected)
    expected = range(int(start // period), int(end // period))
    for r in selected:
        if int(epoch(r["observed_at"]) // period) != r["slot"]:
            raise ValueError(f"Invalid stored slot in availability row {r['sample_id']}")
    votes = Counter(r["slot"] for r in selected if r["voted"] == 1)
    missing = [iso(s * period) for s in expected if s not in slots]
    return {
        "expected_slots": len(expected), "observed_slots": len(slots), "stored_samples": len(selected),
        "missing_slots": len(missing), "missing_percent": round(100 * len(missing) / len(expected), 3),
        "missing_slot_starts": missing, "extra_samples_in_same_slot": sum(n-1 for n in slots.values()),
        "duplicate_message_keys": duplicate_keys(selected), "duplicate_votes": sum(n-1 for n in votes.values()),
        "slots_without_vote": len(expected) - len(votes),
        "samples_received_at_or_after_end": sum(epoch(r["received_at"]) >= end for r in selected),
        "probe_result_counts": dict(Counter(r["probe_result"] for r in selected)),
        "unready_or_unknown": sum(not r["ready_endpoints"] for r in selected),
        "observed_to_received_ms": timing(selected),
        "valid_sample_gaps": gaps([epoch(r["observed_at"]) for r in rows if r["voted"] == 1], start, end, 15)
    }


def gaps(stamps, start, end, threshold):
    """Adjacent intervals clipped to [start,end); elapsed age still includes the known predecessor."""
    times = sorted(stamps)
    before = [t for t in times if t < start]
    after = [t for t in times if t >= end]
    inside = [t for t in times if start <= t < end]
    left = before[-1] if before else start
    right = after[0] if after else end
    limits = [left, *inside, right]
    longest_silence = 0.0
    maximum_age = 0.0
    threshold_gaps = []
    for a, b in zip(limits, limits[1:]):
        lo, hi = max(a, start), min(b, end)
        if lo >= hi:
            continue
        longest_silence = max(longest_silence, hi - lo)
        maximum_age = max(maximum_age, hi - a)
        if a + threshold <= hi and a + threshold < end:
            threshold_gaps.append({"previous": iso(a) if before or a != start or a in inside else None,
                                   "next": iso(b) if after or b != end else None,
                                   "within_window_start": iso(max(lo, a + threshold)),
                                   "within_window_end": iso(hi)})
    return {"previous_boundary_sample": iso(left) if before else None,
            "following_boundary_sample": iso(right) if after else None,
            "max_silence_within_window_s": round(longest_silence, 3),
            "max_age_within_window_s": round(maximum_age, 3),
            "left_boundary_age_unknown": not before and start not in inside,
            "threshold_s": threshold, "gaps_reaching_threshold": threshold_gaps}


def heartbeat_coverage(rows, start, end, period):
    # Each node runs a periodic monotonic timer at its own phase, not on service probe slots.
    selected = [r for r in rows if start <= epoch(r["received_at"]) < end]
    accepted = [r for r in selected if r["accepted"] == 1]
    accepted_with_neighbors = [epoch(r["received_at"]) for r in rows if r["accepted"] == 1]
    return {
        "nominal_heartbeats": int((end-start) // period), "received": len(selected), "accepted": len(accepted),
        "not_accepted": len(selected)-len(accepted), "duplicate_message_keys": duplicate_keys(selected),
        "boot_ids": sorted({r["boot_id"] for r in selected}), "observed_to_received_ms": timing(selected),
        "accepted_receive_gaps": gaps(accepted_with_neighbors, start, end, 20)
    }


def stable_pods(folder, start, end):
    """A Pod UID keeps the same node assignment throughout its lifetime."""
    if not all((folder / name).is_file() for name in ("before.json", "after.json")):
        return set()
    before, after = (json.loads((folder / name).read_text()) for name in ("before.json", "after.json"))
    if epoch(before["at"]) > start or epoch(after["at"]) < end:
        raise ValueError("Pod inventories do not bracket the window")
    def identities(inventory):
        return {(pod["node"], pod["app"], pod["uid"]) for pod in inventory["pods"] if pod["ns"] == "boutique"}
    return identities(before) & identities(after)


def resource_coverage(raw, start, end, period, nodes, services, stable=frozenset()):
    fields = raw["fields"]
    snapshots = {row["message_id"]:row for row in raw["snapshots"]}
    if len(snapshots) != len(raw["snapshots"]):
        raise ValueError("Duplicate resource snapshot ID")
    by_node = {node:[] for node in nodes}
    for row in snapshots.values():
        if not start <= epoch(row["observed_at"]) < end:
            raise ValueError("Resource snapshot outside window")
        by_node[row["node_id"]].append(row)
    node_report = {}
    for node, items in by_node.items():
        # Local monotonic schedules have a different phase on each node.
        stamps = [start, *sorted(epoch(r["observed_at"]) for r in items), end]
        node_report[node] = {
            "nominal_snapshots": int((end-start)/period), "snapshots": len(items),
            "max_silence_within_window_s": round(max(b-a for a,b in zip(stamps,stamps[1:])),3),
            "observed_to_received_ms": timing(items), "node_metric_rows": 0
        }
    pod_report = {s:[] for s in services}
    seen_pods = set()
    for stream in raw["streams"]:
        node = stream["node_id"]
        ids = set()
        nulls = Counter()
        for message_id, *values in stream["rows"]:
            if snapshots[message_id]["node_id"] != node or message_id in ids or len(values) != len(fields):
                raise ValueError(f"Invalid metric row on {node}, snapshot {message_id}")
            ids.add(message_id)
            nulls.update(f for f,v in zip(fields,values) if v is None)
        if not ids:
            continue
        null_counts = {name:nulls[name] for name in fields}
        if stream["scope"] == "node":
            node_report[node].update(node_metric_rows=len(ids), null_fields=null_counts)
            continue
        obs_times = sorted(epoch(snapshots[i]["observed_at"]) for i in ids)
        first, last = obs_times[0], obs_times[-1]
        identity = (node, stream["service_id"], stream["pod_uid"])
        seen_pods.add(identity)
        eligible = [r for r in by_node[node] if identity in stable or first <= epoch(r["observed_at"]) <= last]
        absent = [r["message_id"] for r in eligible if r["message_id"] not in ids]
        pod_report[stream["service_id"]].append({
            "pod_uid":stream["pod_uid"], "node_id":node, "rows":len(ids),
            "placement_basis": "inventory_before_and_after" if identity in stable else "first_to_last_metric",
            "eligible_node_snapshots": len(eligible),
            "absent_within_observed_placement":len(absent), "absent_snapshot_ids":sorted(absent),
            "first_observed_at":iso(first), "last_observed_at":iso(last),
            "max_gap_between_rows_s":round(max((b-a for a,b in zip(obs_times, obs_times[1:])), default=0),3),
            "null_fields":null_counts
        })
    for node, service_id, uid in sorted(stable - seen_pods):
        if service_id not in services:
            continue
        absent = sorted(r["message_id"] for r in by_node[node])
        pod_report[service_id].append({
            "pod_uid":uid, "node_id":node, "rows":0, "placement_basis":"inventory_before_and_after",
            "eligible_node_snapshots":len(absent), "absent_within_observed_placement":len(absent),
            "absent_snapshot_ids":absent, "first_observed_at":None, "last_observed_at":None,
            "max_gap_between_rows_s":None, "null_fields":dict.fromkeys(fields, 0)
        })
    return {"nodes":node_report, "services":pod_report}


def probe_report(probes, start, end, period, service_ids, samples):
    """Join the concurrently started product and summary requests from each scheduled tick."""
    total = int((end-start)/period)
    by_tick = {r["tick"]:r for r in probes}
    if len(by_tick) != len(probes) or any(t < 0 or t >= total for t in by_tick):
        raise ValueError("Duplicate or out-of-range probe tick")
    ids = set(service_ids)
    sample_rows = {(r["service_id"], r["sample_id"]):r for r in samples}
    response_counts, page_counts, exclusions = Counter(), Counter(), Counter()
    pairs_by_service = {name: Counter() for name in service_ids}
    pairs_all, cart_error_statuses = Counter(), Counter()
    durations, offsets, start_skews = [], [], []
    durations_by_outcome = {}
    dashboard_states = {s: Counter() for s in service_ids}
    sample_ages = {s: [] for s in service_ids}
    exceptions = []
    invalid_up_evidence = []
    refs_checked = refs_outside_export = 0
    ticks_missed = []
    for tick in range(total):
        record = by_tick.get(tick)
        if not record:
            ticks_missed.append(tick)
            exclusions["missing_tick"] += 1
            continue
        scheduled = epoch(record["scheduled_at"])
        if abs(scheduled - (start + tick*period)) > .005:
            raise ValueError(f"Unexpected scheduled time for tick {tick}")
        page, summary = record.get("product"), record.get("summary")
        if page is None:
            ticks_missed.append(tick)
            exclusions["no_product_attempt"] += 1
            continue
        code = page.get("http_status")
        result = "success" if page["ok"] else ("transport_error" if code is None else
                    ("http_error" if not 200 <= code < 300 else "unverified_body"))
        if page["ok"] != (code == 200 and page.get("body_verified") is True):
            raise ValueError(f"Product outcome inconsistent at tick {tick}")
        response_counts[str(code) if code is not None else "no_response"] += 1
        page_counts[result] += 1
        durations.append(page["duration_ms"])
        durations_by_outcome.setdefault(result, []).append(page["duration_ms"])
        if summary is None or not summary.get("generated_at") or summary.get("error") or summary.get("http_status") != 200:
            exclusions["summary_unavailable"] += 1
            exceptions.append({"tick":tick, "product":result, "comparison":"summary_unavailable"})
            continue
        services = summary["services"]
        if set(services) != ids:
            raise ValueError(f"Dashboard service set changed at tick {tick}")
        observed_counts = Counter(row["status"] for row in services.values())
        if (set(observed_counts) - {"UP","WARN","DOWN","UNKNOWN"}
                or +Counter(summary["counts"]) != observed_counts):
            raise ValueError(f"Dashboard count mismatch at tick {tick}")
        generated = epoch(summary["generated_at"])
        for service, row in services.items():
            dashboard_states[service][row["status"]] += 1
            ref = row.get("sample_id")
            if ref is None:
                if row["status"] == "UP":
                    invalid_up_evidence.append({"tick":tick,"service":service,"sample_id":None})
                continue
            age = generated - epoch(row["observed_at"])
            sample_ages[service].append(age)
            match = sample_rows.get((service,ref))
            if match is None:
                # A stale pre-window reference can precede the exported boundary sample.
                if row.get("observed_at") and start <= epoch(row["observed_at"]) < end:
                    raise ValueError(f"Missing in-window DB reference {service}/{ref}")
                refs_outside_export += 1
            else:
                if epoch(match["observed_at"]) != epoch(row["observed_at"]):
                    raise ValueError(f"Summary/SQLite observation time mismatch {service}/{ref}")
                refs_checked += 1
                if row["status"] == "UP" and not (match["voted"] and age < 15 and
                        (match["ready_endpoints"] or 0) > 0 and match["probe_result"] == "success"):
                    invalid_up_evidence.append({"tick":tick,"service":service,"sample_id":ref})
        started, finished = epoch(page["started_at"]), epoch(page["finished_at"])
        skew = 1000 * abs(epoch(summary["started_at"])-started)
        offset = 1000 * max(started - generated, generated - finished, 0)
        start_skews.append(skew)
        offsets.append(offset)
        if skew >= period * 1000 or offset >= period * 1000:
            exclusions["outside_pairing_interval"] += 1
            exceptions.append({"tick":tick, "product":result, "comparison":"outside_pairing_interval",
                               "start_skew_ms":round(skew,3), "summary_time_offset_ms":round(offset,3)})
            continue
        frontend = services["frontend"]["status"]
        catalog = services["productcatalogservice"]["status"]
        all_up = observed_counts["UP"] == len(ids)
        for service, row in services.items():
            pairs_by_service[service][result, row["status"]] += 1
        pairs_all[(result,"all_UP" if all_up else "some_non_UP")] += 1
        error_lines = (page.get("error") or "").splitlines()
        if "could not retrieve cart" in error_lines and "cartservice" in services:
            cart_error_statuses[services["cartservice"]["status"]] += 1
        if result != "success" or not all_up:
            exceptions.append({"tick":tick, "product":result, "http_status":code, "frontend":frontend,
                               "productcatalogservice":catalog, "error_excerpt":"\n".join(error_lines[:2]), "non_up":
                                   {s:r["status"] for s,r in services.items() if r["status"] != "UP"},
                               "scheduled_at":record["scheduled_at"], "summary_at":summary["generated_at"]})
    def matrix(counter):
        return [{"product":p, "dashboard":d, "ticks":n} for (p,d),n in sorted(counter.items())]
    return {
        "scheduled":total, "records":len(probes), "requests":sum(page_counts.values()),
        "missing_request_ticks":ticks_missed, "http_statuses":dict(response_counts), "outcomes":dict(page_counts),
        "duration_ms":stats(durations), "duration_ms_by_outcome": {k:stats(v) for k,v in durations_by_outcome.items()},
        "comparable_pairs":sum(pairs_all.values()), "excluded":dict(exclusions),
        "pairing_threshold_s":period, "summary_offset_from_product_interval_ms":stats(offsets),
        "paired_request_start_difference_ms":stats(start_skews),
        "by_service":{name:matrix(pairs) for name,pairs in pairs_by_service.items()},
        "all_services":matrix(pairs_all), "explicit_cart_error_by_cart_status":dict(cart_error_statuses),
        "dashboard_states":{s:dict(counts) for s,counts in dashboard_states.items()},
        "dashboard_sample_age_s":{s:stats(ages) for s,ages in sample_ages.items()},
        "invalid_up_evidence":invalid_up_evidence,
        "references_checked":refs_checked, "references_outside_export":refs_outside_export, "exceptions":exceptions
    }


def analyze(folder):
    meta = json.loads((folder/"window.json").read_text())
    db = json.loads((folder/"collector.json").read_text())
    probes = [json.loads(line) for line in (folder/"probes.jsonl").read_text().splitlines() if line]
    start, end = epoch(meta["start"]), epoch(meta["end"])
    period = meta["period_seconds"]
    if end <= start or start % period or end % period or (end-start) % meta["request_period_seconds"]:
        raise ValueError("Window must align to observation slots and contain whole request periods")
    if start != epoch(db["start"]) or end != epoch(db["end"]) or epoch(db["exported_at"]) < end:
        raise ValueError("Collector export does not cover the run")
    services, nodes = sorted(meta["services"]), sorted(meta["nodes"])
    availability = [r for r in db["availability"] if r["source_id"] == db["availability_source_id"]]
    heartbeats = db["heartbeats"]
    if {s["service_id"] for s in availability} - set(services) or {h["node_id"] for h in heartbeats} - set(nodes):
        raise ValueError("Unexpected service or node in export")
    events = db["incidents"]
    if len({e["event_id"] for e in events}) != len(events):
        raise ValueError("Repeated incident ID")
    if any(epoch(e["opened_at"]) >= end or (e["recovered_at"] and epoch(e["recovered_at"]) < start) for e in events):
        raise ValueError("Event outside observation window")
    return {
        "start":meta["start"], "end":meta["end"], "duration_s":end-start,
        "services":{s:coverage([r for r in availability if r["service_id"] == s],start,end,period) for s in services},
        "nodes":{n:heartbeat_coverage([r for r in heartbeats if r["node_id"] == n],start,end,period) for n in nodes},
        "resources":resource_coverage(db["resources"],start,end,period,nodes,services,stable_pods(folder,start,end)),
        "requests_and_dashboard":probe_report(probes,start,end,meta["request_period_seconds"],services,availability),
        "incidents":{
            "carried_in":[e["event_id"] for e in events if epoch(e["opened_at"]) < start
                          and (not e["recovered_at"] or epoch(e["recovered_at"]) > start)],
            "opened":[e["event_id"] for e in events if start <= epoch(e["opened_at"]) < end],
            "recovered":[e["event_id"] for e in events if e["recovered_at"] and start <= epoch(e["recovered_at"]) < end],
            "still_open_at_end":[e["event_id"] for e in events if not e["recovered_at"] or epoch(e["recovered_at"]) >= end]
        }
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--verify", action="store_true", help="compare recomputed values with saved analysis.json")
    args = parser.parse_args()
    report = analyze(args.folder)
    if args.verify:
        if report != json.loads((args.folder/"analysis.json").read_text()):
            parser.exit(1,"The recomputed analysis differs from analysis.json\n")
        print("Verified service slots, heartbeat intervals, paired product requests and incidents.")
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))

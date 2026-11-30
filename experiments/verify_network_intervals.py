"""Reconcile bounded E5 Agent receipts with Collector history, without network access."""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

NS = 10**9
DIRS = ("rx", "tx")
META = ("network_interval_start", "network_interval_end", "network_rate_status")


def ns(value):
    if value is None:
        return None
    match = re.fullmatch(r"(.+T\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|\+00:00)", value)
    if not match:
        raise ValueError(f"invalid UTC time {value!r}")
    base, frac, _ = match.groups()
    return int(datetime.fromisoformat(base + "+00:00").timestamp()) * NS + int((frac or "").ljust(9, "0"))


def classify(previous, stamp, counts, observed, modern):
    """Baseline is (source time, counters, optional interval start, directional rates)."""
    rates = (None, None)
    start = None
    if stamp is None or (modern and not 0 <= observed - stamp <= 20 * NS):
        return None, "missing_time" if stamp is None else "outside_ttl", start, rates
    if not modern:
        stamp = stamp // 1000 * 1000  # legacy datetime precision
    baseline = (stamp, counts, None, rates)
    if previous is None:
        return baseline, "first", start, rates
    old, prior, old_start, old_rates = previous
    delta = stamp - old
    if delta < 0:
        return (old, prior, None, rates) if modern else previous, "regressed", start, rates
    if delta == 0:
        if counts != prior:
            clean = tuple(a if a == b else None for a, b in zip(counts, prior))
            return (stamp, clean, None, rates) if modern else previous, "repeat_changed", start, rates
        if modern:
            return previous, "repeat", old_start, old_rates
        return previous, "repeat", start, rates
    if modern and delta > 30 * NS:
        return baseline, "long_interval", start, rates
    elapsed = delta / NS
    rates = tuple((v - p) / elapsed if None not in (v, p) and v >= p and elapsed > 0 else None
                  for v, p in zip(counts, prior))
    start = old if any(v is not None for v in rates) else None
    return (stamp, counts, start, rates), "advanced", start, rates


def product_traffic(folder, label, lo, hi):
    lines = (folder / (label + "-probes.jsonl")).read_text().splitlines()
    probes = [json.loads(line) for line in lines]
    slots = Counter()
    outcomes = Counter()
    for row in probes:
        when = ns(row["scheduled_at"])
        if lo <= when < hi:
            slots[(when - lo)// (10 * NS)] += 1
            p = row["product"]
            outcomes["verified" if p["http_status"] == 200 and p["body_verified"] and p["ok"]
                     else "failed"] += 1
    return dict(expected_slots=30, occupied_slots=len(slots), repeated=sum(slots.values()) - len(slots),
                outcomes=outcomes)


def phase(folder, label):
    def read(filename):
        return json.loads((folder / filename).read_text())

    modern = label == "after"
    window = read(label + "-window.json")
    lo, hi = ns(window["start"]), ns(window["end"])
    if hi - lo != 300 * NS:
        raise ValueError("expected a 300-second window")
    history = {}
    for row in read(label + "-history.json")["resources"]:
        at = ns(row["observed_at"])
        if lo <= at < hi:
            key = (row["node_id"], at, row["pod_uid"])
            if key in history:
                raise ValueError(f"duplicate history row {key}")
            history[key] = row
    history_size = len(history)
    receipts = []
    for line in (folder / (label + ".jsonl")).read_text().splitlines():
        receipt = json.loads(line)
        if receipt["path"].strip("/").split("/")[-1] == "resource-snapshots":
            receipts.append(receipt)
    receipts.sort(key=lambda r: (r["agent_id"], r["boot_id"], r["seq"]))
    baselines, legacy_states, seen = {}, {}, {}
    legacy_on_after = defaultdict(Counter)
    totals, groups, reasons, slots = defaultdict(Counter), defaultdict(Counter), Counter(), defaultdict(set)
    errors = []
    ages = []
    measured_intervals = defaultdict(set)
    first_seen = {}
    identities = defaultdict(set)
    raw_changes = defaultdict(Counter)
    last_raw = {}
    warmup = 0
    rejected = Counter()
    for r in receipts:
        at = ns(r["observed_at"])
        if at >= hi:
            continue
        sample = r["sample"]
        boot = (r["agent_id"], r["boot_id"], r["node_id"])
        identity = boot[:2] + (r["seq"],)
        if identity in seen:
            if seen[identity] != r:
                errors.append(f"conflicting receipt {identity}")
            continue
        seen[identity] = r
        active = lo <= at
        if not active:
            warmup += 1
        accepted = r.get("http_status") in (200, 201, 202, 204)
        if active and not accepted:
            rejected[str(r.get("http_status"))] += 1
        if any(sample[k] != r[k] for k in ("seq", "agent_id", "boot_id", "node_id", "observed_at")):
            errors.append(f"receipt header mismatch {identity}")
        raw = {v["pod_uid"]: v for v in r["kubelet_fields"]}
        if len(raw) != len(r["kubelet_fields"]) or set(raw) != {w["pod_uid"] for w in sample["resources"]}:
            errors.append(f"raw UID set mismatch {identity}")
        first_seen.setdefault(boot, at)
        state = baselines.get(boot, {})
        next_state, next_legacy = {}, {}
        for wire in sample["resources"]:
            uid = wire["pod_uid"]
            v = raw[uid]
            key = (uid, v.get("startTime"), v["interface"])
            prev = state.get(key)
            stamp = ns(v["network_time"])
            counts = tuple(v[d + "Bytes"] for d in DIRS)
            if modern:
                legacy, _, _, legacy_rates = classify(
                    legacy_states.get(boot, {}).get(key), stamp, counts, at, False)
                if legacy is not None:
                    next_legacy[key] = legacy
                if active and accepted:
                    for d, expected in zip(DIRS, legacy_rates):
                        category = "null" if expected is None else "measured"
                        legacy_on_after[wire["scope"] + "." + d][category] += 1
            raw_key = (boot, key)
            prior_raw = last_raw.get(raw_key)
            last_raw[raw_key] = (stamp, counts)
            if active:
                if prior_raw is None or None in (prior_raw[0], stamp):
                    transition = "missing_time" if stamp is None else "no_comparable_prior"
                elif stamp == prior_raw[0]:
                    transition = "same_time_identical" if counts == prior_raw[1] else "same_time_changed"
                else:
                    transition = "forward" if stamp > prior_raw[0] else "backward"
                raw_changes[wire["scope"]][transition] += 1
            if modern and (not v["interface"] or not v.get("startTime")):
                baseline, reason, start, rates = None, "missing_identity", None, (None, None)
            else:
                baseline, reason, start, rates = classify(prev, stamp, counts, at, modern)
            if baseline is not None:
                next_state[key] = baseline
            if not active:
                continue
            where = f"{identity} {uid}"
            scope = wire["scope"]
            group = wire["service_id"] or r["node_id"]
            reasons[reason] += 1
            kind = "unavailable" if start is None else "reused" if reason == "repeat" else "measured"
            if modern:
                actual_meta = [ns(wire[META[0]]), ns(wire[META[1]]), wire[META[2]]]
                if actual_meta != [start, stamp if start is not None else None, kind]:
                    errors.append(f"interval metadata {where}")
            if accepted:
                identities[group].add((r["node_id"], uid, v["interface"]))
                slots[group].add((at - lo) // (5 * NS))
            saved = history.pop((r["node_id"], at, uid), None)
            if accepted != (saved is not None):
                errors.append(f"receipt/history presence {where}")
            if saved is not None:
                for field, val in wire.items():
                    stored = saved.get(field)
                    if field in META[:2]:
                        stored, val = ns(stored), ns(val)
                    if field not in saved or val != stored:
                        errors.append(f"history {field} {where}")
            for i, d in enumerate(DIRS):
                rate = wire[d + "_bytes_per_second"]
                expected = rates[i]
                if counts[i] != wire[d + "_bytes"] or (rate is None) != (expected is None) or (
                    rate is not None and expected is not None and not math.isclose(rate, expected, rel_tol=1e-9)):
                    errors.append(f"{d} counters/rate {where}")
                if not accepted:
                    continue
                if counts[i] is None:
                    reasons[d + "_missing_counter"] += 1
                elif prev and stamp is not None and stamp > prev[0] and prev[1][i] is not None and counts[i] < prev[1][i]:
                    reasons[d + "_counter_reset"] += 1
                category = "null" if rate is None else kind
                if category == "measured":
                    interval_key = (boot, key, start, stamp)
                    intervals = measured_intervals[scope + "." + d]
                    if interval_key in intervals:
                        errors.append(f"repeated independent interval {d} {where}")
                    intervals.add(interval_key)
                totals[scope + "." + d][category] += 1
                groups[group + "." + d][category] += 1
            if accepted and kind == "reused":
                ages.append((at - stamp) / NS)
        baselines[boot] = next_state
        legacy_states[boot] = next_legacy
    if history or not history_size:
        errors.append(f"unmatched history {len(history)} of {history_size}")
    traffic = product_traffic(folder, label, lo, hi)
    expected_nodes = {v["node"] for v in read(label + "-deployment.json") if v["pod"].startswith("node-agent-")}
    if len(expected_nodes) != 3 or len(set(slots) - expected_nodes) != 10 or not expected_nodes <= set(slots):
        errors.append("incomplete target roster")
    return dict(window=window, warmup_receipts=warmup, history_rows=history_size,
                legacy_on_same_after=legacy_on_after if modern else None,
                product_http=traffic, source_transitions=raw_changes,
                distinct_measured_intervals={k: len(v) for k, v in measured_intervals.items()},
                identities={g: sorted(ids, key=str) for g, ids in identities.items()},
                boots_with_warmup=sum(t < lo for t in first_seen.values()), boots=len(first_seen),
                rejected_receipts=rejected, classes=reasons, by_scope=totals, by_target=groups,
                occupied_slots={g: len(s) for g, s in slots.items()}, expected_slots_per_target=60,
                max_reused_end_age_seconds=max(ages, default=None), error_count=len(errors), errors=errors[:30])


def check_direct_summary(folder):
    """Compare the direct kubelet read with a receipt for the same native measurement."""
    readings = defaultdict(list)
    targets = {}
    for line in (folder / "after.jsonl").read_text().splitlines():
        r = json.loads(line)
        for w in r["sample"]["resources"]:
            targets[(r["node_id"], w["pod_uid"])] = w["service_id"] or r["node_id"]
        for raw in r["kubelet_fields"]:
            key = (r["node_id"], raw["pod_uid"], raw["network_time"])
            readings[key].append((ns(r["observed_at"]), raw))
    errors, matched, missing = [], Counter(), Counter()
    seen = set()
    for line in (folder / "after-kubelet-direct.jsonl").read_text().splitlines():
        call = json.loads(line)
        when = ns(call["received_at"])
        for record in call["records"]:
            uid = (record["podRef"] or {}).get("uid")
            target = targets.get((call["node"], uid))
            if target is None:  # e.g., redis-cart, outside the ten monitored app services
                continue
            network = record["network"]
            key = (call["node"], uid, network["time"])
            candidates = [r for at, r in readings.get(key, []) if abs(when - at) <= 25 * NS]
            if not candidates:
                missing[target] += 1
                continue
            expected = (record["startTime"], network["name"], network["rxBytes"], network["txBytes"])
            if any(tuple(r[k] for k in ("startTime", "interface", "rxBytes", "txBytes")) != expected
                   for r in candidates):
                errors.append(f"kubelet/receipt disagreement {key}")
                continue
            matched[target] += 1
            seen.add(key)
    if set(matched) != set(targets.values()):
        errors.append("direct comparison did not cover every monitored node and service")
    return dict(matched_by_target=matched, no_matching_timestamp=missing, distinct_measurements=len(seen),
                error_count=len(errors), errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--phase", choices=("before", "after", "both"), default="both")
    args = parser.parse_args()
    labels = ("before", "after") if args.phase == "both" else (args.phase,)
    result = {label: phase(args.directory, label) for label in labels}
    if "after" in labels:
        result["direct"] = check_direct_summary(args.directory)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(int(any(p["error_count"] for p in result.values())))

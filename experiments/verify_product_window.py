"""Independently reconstruct product checks and compare them with concurrent requests and live DOM readings."""
import argparse
from bisect import bisect_right
from collections import Counter
from datetime import datetime, timedelta
from itertools import groupby
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen


def parse(stamp):
    result = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if result.utcoffset() != timedelta(0):
        raise ValueError(f"Expected a UTC timestamp, got {stamp}")
    return result


def load_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def read_samples(raw_rows, product_id):
    """Keep original evidence values alongside normalized timestamps for interval comparisons."""
    ids, keys, rows = set(), set(), []
    for raw in raw_rows:
        key = raw["agent_id"], raw["boot_id"], raw["seq"]
        if raw["sample_id"] in ids or key in keys:
            raise ValueError(f"Duplicate ID or product sample key: {key}")
        if raw["product_id"] != product_id or raw["source_id"] != "product-probe":
            raise ValueError(f"Unexpected probe or product for {key}")
        if (raw["result"] == "success") != (raw["http_status"] == 200 and raw["body_verified"] == 1):
            raise ValueError(f"Inconsistent product outcome for {key}")
        ids.add(raw["sample_id"])
        keys.add(key)
        rows.append(dict(raw, start=parse(raw["observed_at"]), finish=parse(raw["finished_at"]),
                         receipt=parse(raw["received_at"])))
    return rows


def panel_at(rows, at, config):
    available = [row for row in rows if row["finish"] <= at and row["receipt"] <= at]
    recent = [r for r in available if r["finish"] > at - timedelta(minutes=5)]
    failed = [r for r in recent if r["result"] != "success"]
    latest = max((r for r in available if r["start"] >= at - timedelta(days=7)),
                 key=lambda r: (r["start"], r["sample_id"]), default=None)
    fields = ("sample_id", "observed_at", "finished_at", "received_at", "http_status", "duration_ms", "result")
    result = {k: latest[k] if latest is not None else None for k in fields}
    result.update(product_id=config["product"], path=config["product_path"], status="UNKNOWN", reason="no_sample",
                  error=latest["reason"] if latest is not None else None,
                  body_verified=bool(latest["body_verified"]) if latest is not None else None)
    if latest is not None:
        if (at - latest["finish"]).total_seconds() >= 15:
            result["reason"] = "stale"
        else:
            result.update(status="SUCCESS" if latest["result"] == "success" else "FAILURE", reason="observed")
    last_failure = max(failed, key=lambda r: r["finish"]) if failed else None
    result["window"] = dict(seconds=300, attempts=len(recent), failures=len(failed),
                            last_failure_at=last_failure["finished_at"] if last_failure else None)
    return result


def verify_observations(rows, config, probes, frames):
    mismatches, missing, checked = [], Counter(), Counter()
    good_frames, good_summaries = [], {}

    def check(kind, identifier, entry):
        expected = panel_at(rows, parse(entry["generated_at"]), config)
        actual = entry.get("product_check") or {}
        checked[kind] += 1
        differences = {k: {"expected": v, "observed": actual.get(k)} for k, v in expected.items()
                       if k not in actual or actual[k] != v}
        if differences:
            mismatches.append(dict(source=kind, id=identifier, generated_at=entry["generated_at"],
                                   differences=differences))
        return not differences

    for p in probes:
        summary = p.get("summary")
        if summary and summary.get("http_status") == 200 and summary.get("generated_at") and not summary.get("error"):
            if check("summary", p["tick"], summary):
                good_summaries[p["tick"]] = summary
        else:
            missing["summary_unavailable"] += 1

    for i, frame in enumerate(frames):
        if not frame.get("generated_at"):
            missing["frame_no_response"] += 1
            continue
        if not check("browser_api", i, frame):
            continue
        view, api = frame.get("display_product") or {}, frame["product_check"]
        # Check visible panel readings against raw-backed values. The capture also checks labels and screenshots.
        expect_view = {"status": api["status"], "reason": api["reason"], "sample_id": str(api["sample_id"] or "—"),
                       "http": "HTTP " + str(api["http_status"] or "—"), "finished_at": api["finished_at"],
                       "body": "상품 ID 확인" if api["body_verified"] else "상품 ID 미확인",
                       "window": f"최근 5분 실패 {api['window']['failures']} / {api['window']['attempts']}회",
                       "last_failure_at": api["window"]["last_failure_at"], "path": api["path"], "readable": True}
        differences = {k: {"expected": v, "observed": view.get(k)} for k, v in expect_view.items()
                       if k not in view or view[k] != v}
        if frame.get("mismatch") or not frame.get("display_read_at") or differences:
            mismatches.append(dict(source="browser_dom", id=i, generated_at=frame["generated_at"],
                                   capture_error=frame.get("mismatch"), differences=differences))
        else:
            checked["browser_dom"] += 1
            good_frames.append(frame)

    return ({"checked": dict(checked), "unavailable": dict(missing), "mismatches": mismatches},
            good_summaries, sorted(good_frames, key=lambda f: parse(f["display_read_at"])))


def matrix(pairs, excluded):
    grouped = {}
    for page, panel, all_up in pairs:
        code = page["http_status"]
        row = f"HTTP {code}" if code is not None else "no_response"
        if code == 200:
            row += " verified" if page["ok"] else " invalid_body"
        for scope in ("all_pairs", "ten_services_UP") if all_up else ("all_pairs",):
            cell = grouped.setdefault(scope, {}).setdefault(row, {})
            status = panel["status"]
            counts = cell.setdefault(status, {"pairs": 0, "with_recent_failures": 0})
            counts["pairs"] += 1
            counts["with_recent_failures"] += int(panel["window"]["failures"] > 0)
    return {"paired": len(pairs), "excluded": dict(excluded), "matrix": grouped}


def pair_requests(probes, summaries, frames, period):
    # A verdict on one network transaction cannot establish the outcome of another transaction.
    stamps = [parse(f["display_read_at"]) for f in frames]
    with_summary, with_frame = [], []
    exclude_summary, exclude_frame = Counter(), Counter()
    for record in probes:
        page = record.get("product")
        if not page:
            exclude_summary["no_external_request"] += 1
            exclude_frame["no_external_request"] += 1
            continue
        if page["ok"] != (page["http_status"] == 200 and page["body_verified"] is True):
            raise ValueError(f"Inconsistent external product outcome at tick {record['tick']}")
        start, finish = parse(page["started_at"]), parse(page["finished_at"])
        summary = summaries.get(record["tick"])
        if summary is None:
            exclude_summary["no_verified_summary"] += 1
        else:
            at = parse(summary["generated_at"])
            skew = abs((parse(summary["started_at"]) - start).total_seconds())
            offset = max((start - at).total_seconds(), (at - finish).total_seconds(), 0)
            if max(skew, offset) >= period:
                exclude_summary["outside_one_request_period"] += 1
            else:
                with_summary.append((page, summary["product_check"], summary["counts"]["UP"] == 10))

        idx = bisect_right(stamps, finish) - 1
        if idx < 0 or (finish - stamps[idx]).total_seconds() > 5.5:
            exclude_frame["no_verified_frame_within_5_5s"] += 1
        else:
            frame = frames[idx]
            with_frame.append((page, frame["product_check"], frame["display_counts"]["UP"] == 10))
    return {"concurrent_summary": matrix(with_summary, exclude_summary),
            "visible_at_external_completion": matrix(with_frame, exclude_frame)}


def failure_episodes(probes, rows, frames, end, request_period):
    """Consecutive failed external ticks. Attribute only independently failed checks completed in the bracket."""
    episodes = []
    by_tick = {p["tick"]: p for p in probes}
    failed_ticks = sorted(tick for tick, p in by_tick.items() if p.get("product") and not p["product"]["ok"])
    for _, group in groupby(enumerate(failed_ticks), key=lambda pair: pair[1] - pair[0]):
        ticks = [tick for _, tick in group]
        first, last = ticks[0], ticks[-1]
        initial = by_tick[first]["product"]
        start, anchor = parse(initial["started_at"]), parse(initial["finished_at"])
        following = by_tick.get(last + 1)
        if following and following.get("product"):
            boundary, boundary_type = parse(following["product"]["started_at"]), "next_external_success_start"
        elif following:
            boundary, boundary_type = parse(following["scheduled_at"]), "next_skipped_tick"
        else:
            # An absent tick leaves no coverage, including at the right edge of a complete run.
            boundary, boundary_type = min(end, parse(by_tick[last]["scheduled_at"]) + timedelta(
                seconds=request_period)), "window_end_or_missing_tick"
        witnesses = [r for r in rows if start <= r["finish"] < boundary and r["result"] != "success"]
        ids = {r["sample_id"] for r in witnesses}
        times = {r["finished_at"] for r in witnesses}
        first_screen = first_latest = already_visible = None
        prior = next((f for f in reversed(frames) if parse(f["display_read_at"]) <= anchor), None)
        if prior and (anchor - parse(prior["display_read_at"])).total_seconds() <= 5.5:
            panel = prior["product_check"]
            if ((panel["status"] == "FAILURE" and panel["sample_id"] in ids) or
                    panel["window"]["last_failure_at"] in times):
                already_visible = dict(visible_at=prior["display_read_at"], sample_id=panel["sample_id"],
                                       last_failure_at=panel["window"]["last_failure_at"])
        for frame in frames:
            seen = parse(frame["display_read_at"])
            if seen >= boundary:
                break
            if seen < anchor:
                continue
            state = frame["product_check"]
            latest = state["status"] == "FAILURE" and state["sample_id"] in ids
            recent = state["window"]["last_failure_at"] in times
            if not latest and not recent:
                continue
            evidence = dict(generated_at=frame["generated_at"], visible_at=frame["display_read_at"],
                            sample_id=state["sample_id"], last_failure_at=state["window"]["last_failure_at"],
                            seconds_after_first_external_failure=round((seen-anchor).total_seconds(), 3))
            if not first_screen:
                first_screen = dict(evidence, signal="latest_failure" if latest else "recent_failures")
            if latest:
                first_latest = evidence
                break
        first_probe = min(witnesses, key=lambda r: (r["finish"], r["sample_id"]), default=None)
        cluster_first = None if first_probe is None else {
            "sample_id": first_probe["sample_id"], "finished_at": first_probe["finished_at"],
            "received_at": first_probe["received_at"],
            "completion_offset_from_first_external_failure_s": round((first_probe["finish"]-anchor).total_seconds(), 3),
        }
        episodes.append({"external_ticks": ticks, "first_request_at": initial["started_at"],
                         "first_failure_finished_at": initial["finished_at"],
                         "bound_exclusive": boundary.isoformat(), "bound_reason": boundary_type,
                         "external_http_statuses": [by_tick[t]["product"]["http_status"] for t in ticks],
                         "cluster_failed_sample_ids": sorted(ids), "first_cluster_failure": cluster_first,
                         "visible_at_first_external_failure": already_visible, "first_subsequent_screen": first_screen,
                         "first_subsequent_latest_failure_screen": first_latest,
                         "outcome": ("already_visible" if already_visible else "visible_on_followup" if first_screen
                                     else "no_qualifying_screen" if ids
                                     else "no_independent_failure_in_bracket")})
    return episodes


def failed_sample_visibility(samples, frames):
    """Distinguish a displayed sample ID from an aggregate whose backing DB rows include this failure."""
    report = []
    for row in samples:
        if row["result"] == "success":
            continue
        item = {"sample_id": row["sample_id"], "finished_at": row["finished_at"], "http_status": row["http_status"],
                "first_latest_failure_screen": None, "first_in_rolling_count_screen": None,
                "first_named_last_failure_screen": None}
        for frame in frames:
            panel = frame["product_check"]
            at = parse(frame["generated_at"])
            if not (row["receipt"] <= at and at - timedelta(seconds=300) < row["finish"] <= at):
                continue
            if item["first_in_rolling_count_screen"] is None:
                item["first_in_rolling_count_screen"] = frame["display_read_at"]
            if item["first_named_last_failure_screen"] is None and panel["window"]["last_failure_at"] == row["finished_at"]:
                item["first_named_last_failure_screen"] = frame["display_read_at"]
            if item["first_latest_failure_screen"] is None and panel["status"] == "FAILURE" and panel["sample_id"] == row["sample_id"]:
                item["first_latest_failure_screen"] = frame["display_read_at"]
        report.append(item)
    return {"failed_samples_by_request_start": len(report),
            "seen_as_latest_failure": sum(r["first_latest_failure_screen"] is not None for r in report),
            "included_in_visible_5m_count": sum(r["first_in_rolling_count_screen"] is not None for r in report),
            "shown_as_last_failure_time": sum(r["first_named_last_failure_screen"] is not None for r in report),
            "samples": report}


def gap_requests(probes):
    return [r for r in probes if r.get("product") and not (r.get("summary") or {}).get("generated_at")]


def fetch_missing(folder):
    config = json.loads((folder / "window.json").read_text())
    records = []
    for r in gap_requests(load_lines(folder / "probes.jsonl")):
        page = r["product"]
        end = page["finished_at"]
        url = config["collector"].rstrip("/") + "/api/v1/product-state?" + urlencode({"end": end})
        with urlopen(url, timeout=7) as response:
            records.append(dict(tick=r["tick"], at_external_completion=end, external_http=page["http_status"],
                                retrospective=json.load(response)))
    (folder / "retrospective.json").write_text(json.dumps(records, indent=2) + "\n")


def analyze(folder):
    config = json.loads((folder / "window.json").read_text())
    raw = json.loads((folder / "collector.json").read_text())
    probes = load_lines(folder / "probes.jsonl")
    frames = load_lines(folder / "ui" / "frames.jsonl")
    start, end = parse(config["start"]), parse(config["end"])
    if (parse(raw["start"]), parse(raw["end"])) != (start, end) or parse(raw["exported_at"]) < end:
        raise ValueError("Collector export must cover the complete configured window")
    rows = read_samples(raw["product_samples"], config["product"])
    replay, summaries, good_frames = verify_observations(rows, config, probes, frames)
    period = config["request_period_seconds"]
    expected_ticks = int((end-start).total_seconds() / period)
    if [p["tick"] for p in probes] != list(range(expected_ticks)):
        raise ValueError("Incomplete external request log; expected each scheduled tick including explicit skips")
    inside = [r for r in rows if start <= r["start"] < end]
    nominal = config["period_seconds"]
    slots = Counter(int((r["start"] - start).total_seconds() // nominal) for r in inside)
    expected_slots = int((end-start).total_seconds() / nominal)
    episodes = failure_episodes(probes, rows, good_frames, end, period)
    statuses = Counter(f["product_check"]["status"] for f in good_frames)
    lingering = [f for f in good_frames if f["product_check"]["status"] == "SUCCESS"
                 and f["product_check"]["window"]["failures"] > 0]
    retrospective = folder / "retrospective.json"
    retrospect_count = None
    if retrospective.exists():
        stored = json.loads(retrospective.read_text())
        expected = []
        for r in gap_requests(probes):
            page = r["product"]
            end_at = page["finished_at"]
            expected.append(dict(tick=r["tick"], at_external_completion=end_at, external_http=page["http_status"],
                                 retrospective=panel_at(rows, parse(end_at), config)))
        if expected != stored:
            raise ValueError("Historical endpoint responses differ from the read-only DB export")
        retrospect_count = len(stored)
    return {
        "window": {"start": config["start"], "end": config["end"], "product": config["product"]},
        "cluster_probe": {"nominal_slots": expected_slots, "unique_slots": len(slots),
                          "missing_slot_indices": [n for n in range(expected_slots) if n not in slots],
                          "multiple_observations_in_same_slot": len(inside) - len(slots),
                          "results_by_request_start": dict(Counter(row["result"] for row in inside)),
                          "http_status_by_request_start": dict(Counter(str(r["http_status"]) for r in inside))},
        "replay_rule": "At the server generated_at, require both finished_at and received_at <= generated_at. "
                       "Use the latest request start (sample ID breaks ties), UNKNOWN at age >=15s. "
                       "Rolling failures use completed requests in (generated_at - 300s, generated_at].",
        "replay": replay,
        "historical_states_checked_during_summary_gaps": retrospect_count,
        "comparison_rule": "External requests and in-cluster product checks are independent. Pair the same "
                           "scheduled summary when start skew and interval offset are each <10s. The visible "
                           "comparison uses the last verified DOM reading at or before external completion, <=5.5s old.",
        "comparisons": pair_requests(probes, summaries, good_frames, period),
        "failed_probe_visibility": failed_sample_visibility(inside, good_frames),
        "verified_screen_counts": {"latest_status": dict(statuses), "latest_success_with_recent_failure": len(lingering),
                                   "latest_success_with_recent_failure_and_10_UP": sum(
                                       f["display_counts"]["UP"] == 10 for f in lingering)},
        "episode_rule": "Group adjacent failed external request ticks. Look for independent failed probe completions "
                        "from first external request start to next external success start, skipped slot, or window end "
                        "(exclusive). A subsequent verified screen must be read at/after first external failure "
                        "completion and before this boundary; either its latest failure ID or rolling last-failure "
                        "timestamp must reference an in-bracket failure. An already-visible frame may be <=5.5s old. "
                        "Latency starts at first external completion; a negative probe offset means it finished earlier. "
                        "These are sampled brackets, not continuous outages or proof of shared cause.",
        "failure_episode_outcomes": dict(Counter(e["outcome"] for e in episodes)),
        "failure_episodes": episodes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--verify", action="store_true", help="recompute and compare with saved product-analysis.json")
    parser.add_argument("--fetch-missing", action="store_true",
                        help="fetch historical product states for missing live summaries from the same Collector")
    args = parser.parse_args()
    if args.fetch_missing:
        if args.verify:
            parser.error("--verify is offline and cannot fetch new observations")
        fetch_missing(args.folder)
    output = args.folder / "product-analysis.json"
    report = analyze(args.folder)
    if args.verify:
        if report != json.loads(output.read_text()):
            parser.exit(1, "Stored and recomputed product analyses differ.\n")
    else:
        output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    checked = report["replay"]["checked"]
    if report["replay"]["mismatches"] or not all(checked.get(k) for k in ("summary", "browser_api", "browser_dom")):
        parser.exit(1, f"Product replay mismatch or missing evidence. See {output}\n")
    print(f"Verified {checked['summary']} summaries and {checked['browser_dom']} browser frames. "
          f"Independent failed request episodes: {len(report['failure_episodes'])}.")

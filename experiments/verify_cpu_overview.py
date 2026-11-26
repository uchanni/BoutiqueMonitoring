"""Offline independent audit of E1 overview screenshots, Collector samples and run times."""
import argparse
import hashlib
import json
import re
import struct
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path


STAGES = ("normal", "warn", "recovered")
RULE = "cpu-overload-v1"
INSTANCE = ("node_id", "namespace", "pod_uid", "container_name", "container_started_at")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(parsed.utcoffset() is not None, f"timestamp without timezone: {value}")
    return parsed


def read_json(directory, filename):
    return json.loads((directory / filename).read_text())


def percentage(row):
    limit = Decimal(str(row["cpu_limit_cores"]))
    check(limit > 0, f"sample {row['sample_id']}: non-positive CPU limit")
    actual = Decimal(str(row["cpu_cores"])) * 100 / limit
    check(actual == Decimal(str(row["utilization_pct"])), f"sample {row['sample_id']}: CPU percentage differs")
    return actual


def verify_proof(event, incident, history, phase):
    """Validate the witnesses in order against all eligible samples from this container."""
    opening = phase == "opening"
    evidence = incident[phase]
    ids = event[phase + "_sample_ids"]
    n = 3 if opening else 2
    check(ids == evidence["sample_ids"] and len(ids) == len(set(ids)) == n, phase + ": witness IDs")
    instance = tuple(event[key] for key in INSTANCE)
    rows = sorted((row for row in history if tuple(row[key] for key in INSTANCE) == instance),
                  key=lambda r: (timestamp(r["observed_at"]), r["sample_id"]))
    index = {row["sample_id"]: i for i, row in enumerate(rows)}
    check(all(key in index for key in ids), phase + ": missing witness for event container")
    run = rows[index[ids[0]]:index[ids[-1]] + 1]
    check([r["sample_id"] for r in run if r["voted"]] == ids, phase + ": witnesses are not consecutive votes")
    votes = [rows[index[key]] for key in ids]
    check(len({(r["agent_id"], r["boot_id"]) for r in run}) == 1, phase + ": agent restarted")
    previous_native = None
    for i, r in enumerate(run):
        check(r["service_id"] == "frontend" and r["namespace"] == "boutique" and r["container_name"] == "server",
              phase + ": foreign service or container")
        check(Decimal(str(r["cpu_limit_cores"])) == Decimal("0.2"), phase + ": expected frontend limit of 200m")
        pct = percentage(r)
        native = timestamp(r["cpu_observed_at"])
        if i:
            gap = (timestamp(r["observed_at"]) - timestamp(run[i-1]["observed_at"])).total_seconds()
            check(0 < gap <= 7.5, phase + ": missed poll between witnesses")
            if r["voted"]:
                check(0 < (native - previous_native).total_seconds() < 20, phase + ": nonconsecutive kubelet measurements")
            else:
                check(native == previous_native, phase + ": non-voting sample interrupts streak")
        check(pct >= 80 if opening else pct < 70, phase + ": threshold not met")
        previous_native = native
    decided_at = "opened_at" if opening else "recovered_at"
    check(timestamp(votes[-1]["received_at"]) == timestamp(event[decided_at]) == timestamp(incident[decided_at]),
          phase + ": decision timestamp differs from last witness receipt")
    condition = "80% 이상 3회 연속" if opening else "70% 미만 2회 연속"
    text = evidence["summary"]
    check(condition in text, phase + ": displayed condition differs")
    measured = re.findall(r"([\d.]+)%", text.partition(condition)[2])
    check(len(measured) == n, phase + ": displayed percentage count")
    result = []
    for r, shown in zip(votes, measured):
        pct = percentage(r)
        check(abs(Decimal(shown) - pct) <= Decimal("0.0005"), phase + ": displayed percentage differs")
        result.append({key: r[key] for key in ("sample_id", "cpu_observed_at", "received_at", "cpu_cores",
                                               "cpu_limit_cores", "utilization_pct")})
    return result


def verify_png(directory, name, expected):
    data = (directory / (name + ".png")).read_bytes()
    check(data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (1440, 900),
          name + ": expected 1440x900 PNG")
    check(hashlib.sha256(data).hexdigest() == expected, name + ": screenshot hash differs")


def by_service(records, name):
    matches = [r for r in records if r["service_id"] == name]
    check(len(matches) == 1, f"expected one entry for {name}, found {len(matches)}")
    return matches[0]


def validate_scene(directory, name, scene, event, placement, samples):
    event_id = event["event_id"]
    active = name == "warn"
    expected_status = "WARN" if active else "UP"
    cpu_status = "WARN" if active else "NORMAL"
    verify_png(directory, name, scene["png_sha256"])
    view = scene["overview"]
    check((view["width"], view["height"], view["scrollY"], view["scrollWidth"]) == (1440, 900, 0, 1440),
          name + ": main view dimensions or scroll position")
    summary = scene["summary"]
    check(len(summary["services"]) == len(view["services"]) == 10, name + ": service count")
    counts = {k: 0 for k in ("UP", "WARN", "DOWN", "UNKNOWN")}
    for row in summary["services"]:
        counts[row["status"]] += 1
        dom = by_service(view["services"], row["service_id"])
        check(dom["status"] == row["status"], name + ": DOM status differs from summary")
    check(counts == summary["counts"] == {r["status"]: r["count"] for r in view["counts"]}, name + ": counters")
    check(scene["charts"]["service"] == scene["trends"]["service_id"] == "frontend", name + ": selected service")
    check({c["metric"] for c in scene["charts"]["charts"]} == {"cpu_cores","memory_mib","p95_ms","timeout_count"},
          name + ": trend charts")
    service = by_service(summary["services"], "frontend")
    check(service["status"] == expected_status and service["sample"]["probe_result"] == "success"
          and service["sample"]["ready_endpoints"] >= 1, name + ": frontend service availability")
    cpu = scene["cpu_state"]
    displayed_cpu = {}
    for svc in ("frontend", "paymentservice"):
        r = by_service([c for c in cpu["containers"] if c["namespace"] == "boutique" and c["container_name"] == "server"], svc)
        deployed = placement[svc]
        check(r["pod_uid"] == deployed["pod_uid"] and r["node_id"] == deployed["node_id"]
              and timestamp(r["container_started_at"]) == timestamp(deployed["container_started_at"]),
              name + ": deployed container identity differs for " + svc)
        limit = deployed["cpu_limit"]
        limit_cores = Decimal(limit[:-1]) / 1000 if limit.endswith("m") else Decimal(limit)
        check(Decimal(str(r["cpu_limit_cores"])) == limit_cores, name + ": CPU limit differs for " + svc)
        check(r["sample_id"] in samples, f"{name}: {svc} sample {r['sample_id']} missing from CPU history")
        raw = samples[r["sample_id"]]
        for key, value in r.items():
            if key != "status":
                check(raw[key] == value, f"{name}: {svc} current sample field {key} differs from history")
        displayed_cpu[svc] = {"sample_id":r["sample_id"], "status":r["status"],
                              "utilization_pct":None if r["utilization_pct"] is None else float(percentage(r))}
        if svc == "frontend":
            check(r["container_started_at"] == event["container_started_at"] and r["status"] == cpu_status,
                  name + ": target CPU state or container start differs")
    if active:
        warn = [w for w in service["warnings"] if w["kind"] == "cpu" and w["event_id"] == event_id]
        check(len(warn) == 1 and warn[0]["pod_uid"] == event["pod_uid"] and warn[0]["reason"] in service["reason"],
              name + ": frontend WARN reason")
    feed = scene["incidents"]
    for group, key, expected in [("open","open",int(active)), ("recovered","recent_recovered",int(name == "recovered"))]:
        entries = feed[key]
        check(sum(e["event_id"] == event_id for e in entries) == expected, name + ": incident list membership")
        panel = scene["panels"][group]
        box = panel["bounds"]
        check(0 <= box["x"] < box["x"] + box["width"] <= 1440 and 0 <= box["y"] < box["y"] + box["height"] <= 900,
              name + ": incident card clipped")
        check(panel["count"] == feed[group + "_count"], name + ": incident counter")
        if expected:
            raw = next(e for e in entries if e["event_id"] == event_id)
            check(scene["event"] == raw and raw["target"] == f"frontend · {event['pod_uid']}/server"
                  and raw["kind"] == "cpu" and raw["service_ids"] == ["frontend"], name + ": incident identity")
            fields = panel["fields"]
            for key_name in ("event_id", "severity", "target"):
                check(fields[key_name] == raw[key_name], name + ": displayed " + key_name)
            phase = "opening" if active else "recovery"
            check(fields[phase] == raw[phase]["summary"], name + ": displayed evidence")
            for key_name in ("opened_at", "recovered_at"):
                if raw[key_name]:
                    check(fields[key_name]["utc"] == raw[key_name], name + ": displayed " + key_name)
    matches = [r for r in cpu["events"] if r["event_id"] == event_id]
    check(len(matches) == int(name != "normal"), name + ": CPU event missing or duplicate")
    if matches:
        e = matches[0]
        check(e == scene["cpu_event"], name + ": CPU event differs from API")
        check(all(e[k] == event[k] for k in (*INSTANCE, "service_id", "opened_at", "opening_sample_ids",
                                              "event_id", "rule_version", "severity")), name + ": CPU event changed")
        check(scene["event"]["recovered_at"] == e["recovered_at"] == (None if active else event["recovered_at"]),
              name + ": recovery timestamp")
    return {"captured_at": scene["captured_at"], "frontend": expected_status, "counts": counts, "cpu": displayed_cpu,
            "control": by_service(summary["services"], "paymentservice")["status"]}


def verify(directory):
    capture = read_json(directory, "capture.json")
    timeline = read_json(directory, "timeline.json")
    history = read_json(directory, "cpu-history.json")["samples"]
    samples = {r["sample_id"]:r for r in history}
    check(len(samples) == len(history), "duplicate sample_id in history")
    scenes = capture["scenes"]
    if set(scenes) == {"normal"} and "finished_at" in timeline:
        verify_png(directory, "normal", scenes["normal"]["png_sha256"])
        uid = by_service(timeline["deployment"], "frontend")["pod_uid"]
        begin, end = (timestamp(timeline[k]) for k in ("load_started_at", "load_stopped_at"))
        observed = [r for r in history if r["pod_uid"] == uid and r["container_name"] == "server"
                    and r["voted"] and begin <= timestamp(r["cpu_observed_at"]) < end]
        return {"verdict":"incomplete", "stop_reason":timeline["stop_reason"],
                "available_scenes":list(scenes), "missing_scenes":["warn","recovered"],
                "load_seconds":(end-begin).total_seconds(), "voted_target_samples_in_load":len(observed),
                "voted_target_samples_at_or_above_80":sum(percentage(r) >= 80 for r in observed),
                "target_observations":[[r["sample_id"],r["cpu_observed_at"],r["utilization_pct"]] for r in observed]}
    check(capture["page_loads"] == 1 and "error" not in capture and set(scenes) == set(STAGES),
          "incomplete single-tab capture")
    active, recovered = scenes["warn"]["event"], scenes["recovered"]["event"]
    event = scenes["recovered"]["cpu_event"]
    check(active["event_id"] == recovered["event_id"] == event["event_id"] and active["opening"] == recovered["opening"]
          and active["rule_version"] == recovered["rule_version"] == event["rule_version"] == RULE
          and active["severity"] == recovered["severity"] == event["severity"] == "WARNING", "incident continuity")
    check(active["event_id"] not in scenes["normal"]["prior_ids"] and active["recovery"] is None, "preexisting incident")
    deploy = timeline["deployment"]
    placements = deploy.values() if isinstance(deploy, dict) else deploy
    placement = {r["service_id"]: r for r in placements}
    check(event["pod_uid"] == placement["frontend"]["pod_uid"] and event["namespace"] == "boutique"
          and event["container_name"] == "server", "target deployment differs")
    report = {n: validate_scene(directory, n, scenes[n], event, placement, samples) for n in STAGES}
    proof = {p: verify_proof(event, recovered, history, p) for p in ("opening", "recovery")}
    start, stop = (timestamp(timeline[k]) for k in ("load_started_at", "load_stopped_at"))
    opened, closed = (timestamp(event[k]) for k in ("opened_at", "recovered_at"))
    normal, warn, final = [timestamp(scenes[n]["captured_at"]) for n in STAGES]
    check(timestamp(timeline["baseline_at"]) <= normal <= start <= warn <= stop <= final <= timestamp(timeline["finished_at"]),
          "operator and browser chronology")
    check(timestamp(scenes["normal"]["incidents"]["generated_at"]) <= opened <= timestamp(scenes["warn"]["incidents"]["generated_at"])
          < closed <= timestamp(scenes["recovered"]["incidents"]["generated_at"]), "Collector chronology")
    # Select control samples using the Collector receipt clock throughout.
    control_start = scenes["normal"]["incidents"]["generated_at"]
    control_end = scenes["warn"]["incidents"]["generated_at"]
    control = [r for r in history if r["pod_uid"] == placement["paymentservice"]["pod_uid"]
               and r["node_id"] == placement["paymentservice"]["node_id"] and r["namespace"] == "boutique"
               and r["service_id"] == "paymentservice" and r["container_name"] == "server"
               and r["voted"] and timestamp(control_start) < timestamp(r["received_at"]) <= timestamp(control_end)]
    check(bool(control), "no control votes between normal and warning snapshots")
    before = {e["event_id"] for e in scenes["normal"]["cpu_state"]["events"]}
    other = [e for e in scenes["recovered"]["cpu_state"]["events"] if e["event_id"] not in before
             and e["event_id"] != event["event_id"]]
    return {"verdict":"pass", "event_id":event["event_id"], "target_pod_uid":event["pod_uid"], "context":timeline["context"],
            "opened_at":event["opened_at"], "recovered_at":event["recovered_at"], "scenes":report, **proof,
            "load_started_at":timeline["load_started_at"], "load_stopped_at":timeline["load_stopped_at"],
            "clock_note":"Load and screenshot times use the operator host clock. CPU events use the Collector clock.",
            "load_to_warning_screen_seconds":(warn-start).total_seconds(), "release_to_recovery_screen_seconds":(final-stop).total_seconds(),
            "control_pod_uid":placement["paymentservice"]["pod_uid"], "control_window_collector_utc":[control_start,control_end],
            "control_votes_normal_to_warning":[r["sample_id"] for r in control],
            "control_peak_pct":float(max(percentage(r) for r in control)), "other_new_cpu_event_ids":[e["event_id"] for e in other]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    result = verify(parser.parse_args().directory)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    sys.exit(0 if result["verdict"] == "pass" else 1)

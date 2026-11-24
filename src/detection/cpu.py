"""One vote per fresh kubelet measurement for one running container."""

import json
from datetime import datetime, timedelta
from uuid import uuid4

from src.collector.common import native_utc, utc_text

RULE_VERSION = "cpu-overload-v1"
OPEN_PCT, RECOVER_PCT = 80, 70
OPEN_COUNT, RECOVER_COUNT = 3, 2
FRESHNESS = timedelta(seconds=20)
# A missing 5-second poll interrupts the streak. Allow scheduling jitter.
MAX_POLL_GAP = timedelta(seconds=7.5)
CLOCK_SKEW = timedelta(seconds=5)


def apply_vote(db, *, key, instance, sample, sample_id, pct, native, now, event, pending):
    """Update one event and return the remaining streak and the current CPU state."""
    status = "WARN" if event else "NORMAL"
    qualifies = pct < RECOVER_PCT if event else pct >= OPEN_PCT
    pending = pending + [sample_id] if qualifies else []
    if event:
        db.execute("UPDATE cpu_events SET last_observed_at=?,last_sample_id=? WHERE event_id=?",
                   (native, sample_id, event["event_id"]))
        if len(pending) == RECOVER_COUNT:
            db.execute("""UPDATE cpu_events SET recovered_at=?,recovery_sample_ids=?
                          WHERE event_id=?""", (utc_text(now), json.dumps(pending), event["event_id"]))
            pending, status = [], "NORMAL"
    elif len(pending) == OPEN_COUNT:
        db.execute("""INSERT INTO cpu_events(event_id,node_id,namespace,pod_uid,container_name,
                      container_started_at,service_id,opened_at,last_observed_at,last_sample_id,
                      severity,rule_version,opening_sample_ids)
                      VALUES (?,?,?,?,?,?,?,?,?,?,'WARNING',?,?)""",
                   (str(uuid4()), *key, instance, sample.service_id, utc_text(now), native,
                    sample_id, RULE_VERSION, json.dumps(pending)))
        pending, status = [], "WARN"
    return pending, status


def instant_key(timestamp):
    # Without the trailing zone letter a fractional prefix sorts before its
    # nonzero nanosecond extension (e.g. .123456 < .123456001).
    return timestamp[:-1] if timestamp else ""


def evaluate_cpu(db, message, message_id, previous_snapshot, sample, sample_id, pct, now, node_status):
    key = (message.node_id, sample.namespace, sample.pod_uid, sample.container_name)
    key_sql = "node_id=? AND namespace=? AND pod_uid=? AND container_name=?"
    track = db.execute("SELECT * FROM cpu_tracks WHERE " + key_sql, key).fetchone()
    started, native = sample.container_started_at, sample.cpu_observed_at
    latest_allowed = native_utc(utc_text(min(now, message.observed_at) + CLOCK_SKEW))
    prior_start = track["instance_start"] if track else None
    valid_start = started if started and instant_key(started) <= instant_key(latest_allowed) else None
    instance = max((valid_start, prior_start), key=instant_key)
    same = bool(track and instance == prior_start)
    watermark = track["watermark"] if same else None
    continuous = same and (
        track["message_id"] == previous_snapshot and track["agent_id"] == message.agent_id
        and track["boot_id"] == message.boot_id and track["limit_cores"] == sample.cpu_limit_cores
        and message.observed_at - datetime.fromisoformat(track["poll_at"]) <= MAX_POLL_GAP
    )
    pending = json.loads(track["pending"]) if continuous else []
    status, voted = "UNKNOWN", 0
    trustworthy_time = (
        native and started and started == instance and instant_key(native) >= instant_key(started)
        and instant_key(utc_text(now - FRESHNESS)) < instant_key(native) <= instant_key(latest_allowed)
    )
    if trustworthy_time and pct is not None and node_status != "SUSPECTED" and instant_key(native) >= instant_key(watermark):
        event = db.execute(
            "SELECT event_id FROM cpu_events WHERE " + key_sql +
            " AND container_started_at=? AND recovered_at IS NULL", (*key, instance),
        ).fetchone()
        status = "WARN" if event else "NORMAL"
        if native != watermark:
            voted = 1
            if watermark and datetime.fromisoformat(native) - datetime.fromisoformat(watermark) >= FRESHNESS:
                pending = []
            pending, status = apply_vote(db, key=key, instance=instance, sample=sample, sample_id=sample_id,
                                         pct=pct, native=native, now=now, event=event, pending=pending)
    else:
        pending = []
    if trustworthy_time and instant_key(native) > instant_key(watermark):
        watermark = native
    db.execute("""INSERT OR REPLACE INTO cpu_tracks(node_id,namespace,pod_uid,container_name,instance_start,
                  watermark,message_id,poll_at,agent_id,boot_id,limit_cores,pending)
                  VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
               (*key, instance, watermark, message_id, utc_text(message.observed_at), message.agent_id,
                message.boot_id, sample.cpu_limit_cores, json.dumps(pending)))
    db.execute("UPDATE cpu_samples SET status=?,voted=? WHERE sample_id=?", (status, voted, sample_id))

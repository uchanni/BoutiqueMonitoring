"""E3 latency rule for a single logical TCP path; called in the ingest transaction."""

import json
from datetime import timedelta
from uuid import uuid4

from src.collector.common import utc_text

THRESHOLD_MS = 250
SLOT_SECONDS = 5
FRESHNESS = timedelta(seconds=15)
RULE_VERSION = "path-latency-v1"
STREAM = ("agent_id", "boot_id", "source_pod_uid")


def stream(row):
    return tuple(row[field] for field in STREAM)


def admit(db, path_id, sample, slot, now):
    if now - sample.observed_at >= FRESHNESS:
        return False
    previous = db.execute(
        """SELECT agent_id,boot_id,source_pod_uid,seq,slot FROM path_samples
                             WHERE path_id=? AND voted=1 ORDER BY slot DESC LIMIT 1""",
        (path_id,),
    ).fetchone()
    if previous is None:
        return True
    if slot <= previous["slot"]:
        return False
    identity = (sample.agent_id, sample.boot_id, sample.source_pod_uid)
    if identity == stream(previous):
        return sample.seq > previous["seq"]
    # A delayed message from a superseded probe cannot reacquire this path.
    seen = db.execute(
        """SELECT 1 FROM path_samples WHERE path_id=? AND voted=1
                         AND agent_id=? AND boot_id=? AND source_pod_uid=? LIMIT 1""",
        (path_id, *identity),
    ).fetchone()
    return seen is None


def evaluate(db, path_id, now):
    votes = db.execute(
        """SELECT * FROM path_samples WHERE path_id=? AND voted=1
                          ORDER BY slot DESC LIMIT 3""",
        (path_id,),
    ).fetchall()
    latest = votes[0]
    event = db.execute(
        "SELECT event_id FROM path_events WHERE path_id=? AND recovered_at IS NULL", (path_id,)
    ).fetchone()
    if event:
        db.execute(
            "UPDATE path_events SET last_observed_at=?,last_sample_id=? WHERE event_id=?",
            (latest["observed_at"], latest["sample_id"], event["event_id"]),
        )
    required = 2 if event else 3
    streak = votes[:required]
    if len(streak) < required:
        return
    for i, row in enumerate(streak):
        if row["slot"] != latest["slot"] - i or stream(row) != stream(latest):
            return
        if row["result"] != "success" or row["latency_ms"] is None:
            return
        qualifies = row["latency_ms"] <= THRESHOLD_MS if event else row["latency_ms"] > THRESHOLD_MS
        if not qualifies:
            return
    ids = json.dumps([row["sample_id"] for row in reversed(streak)])
    if event:
        db.execute(
            "UPDATE path_events SET recovered_at=?,recovery_sample_ids=? WHERE event_id=?",
            (utc_text(now), ids, event["event_id"]),
        )
    else:
        db.execute(
            """INSERT INTO path_events(event_id,path_id,opened_at,last_observed_at,last_sample_id,
                      severity,rule_version,threshold_ms,opening_sample_ids)
                      VALUES(?,?,?,?,?,'WARNING',?,?,?)""",
            (
                str(uuid4()),
                path_id,
                utc_text(now),
                latest["observed_at"],
                latest["sample_id"],
                RULE_VERSION,
                THRESHOLD_MS,
                ids,
            ),
        )

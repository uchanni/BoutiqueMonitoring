"""Latency and failure rules for one TCP path, evaluated inside the ingest transaction."""

import json
from datetime import timedelta
from uuid import uuid4

from src.collector.common import utc_text

THRESHOLD_MS = 250
SLOT_SECONDS = 5
FRESHNESS = timedelta(seconds=15)
LATENCY_RULE = "path-latency-v1"
FAILURE_RULE = "path-failure-v1"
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


def signal(row):
    if row["result"] in ("error", "timeout"):
        return FAILURE_RULE
    if row["result"] == "success" and row["latency_ms"] is not None:
        return LATENCY_RULE if row["latency_ms"] > THRESHOLD_MS else "recovery"
    return None


def evaluate(db, path_id, now):
    votes = db.execute(
        """SELECT * FROM path_samples WHERE path_id=? AND voted=1
           ORDER BY slot DESC LIMIT 3""",
        (path_id,),
    ).fetchall()
    latest = votes[0]
    db.execute(
        """UPDATE path_events SET last_observed_at=?,last_sample_id=?
           WHERE path_id=? AND recovered_at IS NULL""",
        (latest["observed_at"], latest["sample_id"], path_id),
    )
    outcome = signal(latest)
    if outcome is None:
        return
    recovering = outcome == "recovery"
    required = 2 if recovering else 3
    streak = votes[:required]
    if len(streak) < required or any(
        row["slot"] != latest["slot"] - i or stream(row) != stream(latest) or signal(row) != outcome
        for i, row in enumerate(streak)
    ):
        return
    ids = json.dumps([row["sample_id"] for row in reversed(streak)])
    if recovering:
        # Both rules require the same two fresh, fast successes. Each keeps its own incident ID.
        db.execute(
            """UPDATE path_events SET recovered_at=?,recovery_sample_ids=?
               WHERE path_id=? AND rule_version IN (?,?) AND recovered_at IS NULL""",
            (utc_text(now), ids, path_id, LATENCY_RULE, FAILURE_RULE),
        )
        return
    severity = "CRITICAL" if outcome == FAILURE_RULE else "WARNING"
    db.execute(
        """INSERT INTO path_events(event_id,path_id,opened_at,last_observed_at,last_sample_id,
                  severity,rule_version,threshold_ms,opening_sample_ids)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(path_id,rule_version) WHERE recovered_at IS NULL DO NOTHING""",
        (
            str(uuid4()),
            path_id,
            utc_text(now),
            latest["observed_at"],
            latest["sample_id"],
            severity,
            outcome,
            THRESHOLD_MS,
            ids,
        ),
    )

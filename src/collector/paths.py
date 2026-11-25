"""TCP probe samples, path incidents and 15-minute statistics."""

import json
from contextlib import closing
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.collector.common import Count, Identifier, UtcTimestamp, utc_text
from src.detection.path import (
    FAILURE_RULE,
    FRESHNESS,
    LATENCY_RULE,
    SLOT_SECONDS,
    admit,
    evaluate,
)

WINDOW = timedelta(minutes=15)


class PathSample(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: Identifier
    boot_id: Identifier
    seq: Count
    source_id: Identifier
    source_pod_uid: Identifier
    destination_id: Identifier
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]
    method: Literal["tcp_connect"]
    observed_at: UtcTimestamp
    result: Literal["success", "error", "timeout", "unknown"]
    latency_ms: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] | None

    @model_validator(mode="after")
    def check_latency(self):
        if (self.result == "success") != (self.latency_ms is not None):
            raise ValueError("only a successful TCP connection has a latency_ms measurement")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS tcp_paths (
    path_id INTEGER PRIMARY KEY, source_id TEXT NOT NULL, destination_id TEXT NOT NULL,
    port INTEGER NOT NULL, method TEXT NOT NULL, UNIQUE(source_id,destination_id,port,method)
);
CREATE TABLE IF NOT EXISTS path_samples (
    sample_id INTEGER PRIMARY KEY AUTOINCREMENT, path_id INTEGER NOT NULL REFERENCES tcp_paths(path_id),
    agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL, source_pod_uid TEXT NOT NULL,
    observed_at TEXT NOT NULL, received_at TEXT NOT NULL, result TEXT NOT NULL, latency_ms REAL,
    slot INTEGER NOT NULL, voted INTEGER NOT NULL, UNIQUE(agent_id,boot_id,seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS path_one_vote ON path_samples(path_id,slot) WHERE voted=1;
CREATE INDEX IF NOT EXISTS path_voting_stream ON path_samples(path_id,agent_id,boot_id,source_pod_uid) WHERE voted=1;
CREATE INDEX IF NOT EXISTS path_observations ON path_samples(path_id,observed_at);
CREATE INDEX IF NOT EXISTS path_history_time ON path_samples(observed_at);
CREATE TABLE IF NOT EXISTS path_events (
    event_id TEXT PRIMARY KEY, path_id INTEGER NOT NULL REFERENCES tcp_paths(path_id),
    opened_at TEXT NOT NULL, last_observed_at TEXT NOT NULL, recovered_at TEXT,
    last_sample_id INTEGER NOT NULL, severity TEXT NOT NULL, rule_version TEXT NOT NULL,
    threshold_ms REAL NOT NULL, opening_sample_ids TEXT NOT NULL, recovery_sample_ids TEXT NOT NULL DEFAULT '[]'
);
-- Older E3 databases admit only one incident per path. Keep every event and sample intact.
BEGIN IMMEDIATE;
CREATE UNIQUE INDEX IF NOT EXISTS path_one_open_per_rule ON path_events(path_id,rule_version) WHERE recovered_at IS NULL;
DROP INDEX IF EXISTS path_one_open;
COMMIT;
CREATE INDEX IF NOT EXISTS path_recovery ON path_events(recovered_at);
"""

PATH_FIELDS = "p.source_id,p.destination_id,p.port,p.method"
SAMPLE_FIELDS = """s.sample_id,s.agent_id,s.boot_id,s.seq,s.source_pod_uid,s.observed_at,s.received_at,
                   s.result,s.latency_ms,s.voted"""


def prune(db, cutoff):
    db.execute("DELETE FROM path_samples WHERE observed_at < ?", (cutoff,))
    db.execute("DELETE FROM path_events WHERE recovered_at < ?", (cutoff,))
    db.execute("""DELETE FROM tcp_paths WHERE NOT EXISTS
                  (SELECT 1 FROM path_samples s WHERE s.path_id=tcp_paths.path_id) AND NOT EXISTS
                  (SELECT 1 FROM path_events e WHERE e.path_id=tcp_paths.path_id)""")


def window_stats(db, path_id, start, end):
    # Include each stored attempt once, including late arrivals. Votes are a rule input only.
    rows = db.execute(
        """SELECT result,latency_ms FROM path_samples WHERE path_id=?
                         AND observed_at>? AND observed_at<=?""",
        (path_id, start, end),
    )
    return probe_stats(rows)


def probe_stats(rows):
    rows = list(rows)
    latencies = sorted(r["latency_ms"] for r in rows if r["result"] == "success" and r["latency_ms"] is not None)
    n = len(latencies)
    attempts = sum(r["result"] != "unknown" for r in rows)
    errors = sum(r["result"] == "error" for r in rows)
    timeouts = sum(r["result"] == "timeout" for r in rows)
    return {
        "p95_ms": latencies[(95 * n + 99) // 100 - 1] if n else None,
        "attempt_count": attempts,
        "success_count": attempts - errors - timeouts,
        "error_count": errors,
        "timeout_count": timeouts,
        "error_rate": (errors + timeouts) / attempts if attempts else None,
    }


def path_status(latest, cutoff, active):
    status = "UNKNOWN"
    if latest and latest["voted"] and latest["observed_at"] > cutoff and latest["result"] != "unknown":
        if FAILURE_RULE in active:
            status = "FAILED"
        elif latest["result"] == "success":
            status = "WARN" if LATENCY_RULE in active else "NORMAL"
    return status


def path_router(connect, clock, retention):
    router = APIRouter()

    @router.post("/api/v1/path-samples")
    def ingest(sample: PathSample):
        path = (sample.source_id, sample.destination_id, sample.port, sample.method)
        key = (sample.agent_id, sample.boot_id, sample.seq)
        observed = utc_text(sample.observed_at)
        body = (*path, sample.source_pod_uid, observed, sample.result, sample.latency_ms)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = clock()
            prior = db.execute(
                f"""SELECT {PATH_FIELDS},s.source_pod_uid,s.observed_at,s.result,s.latency_ms
                                   FROM path_samples s JOIN tcp_paths p USING(path_id)
                                   WHERE s.agent_id=? AND s.boot_id=? AND s.seq=?""",
                key,
            ).fetchone()
            if prior:
                if tuple(prior) != body:
                    raise HTTPException(409, "different content for existing path sample key")
                return {"result": "duplicate"}
            if sample.observed_at > now + timedelta(seconds=SLOT_SECONDS):
                raise HTTPException(422, "observed_at exceeds allowed clock skew")
            if sample.observed_at < now - retention:
                return {"result": "expired"}
            db.execute(
                "INSERT OR IGNORE INTO tcp_paths(source_id,destination_id,port,method) VALUES(?,?,?,?)", path
            )
            path_id = db.execute(
                """SELECT path_id FROM tcp_paths WHERE source_id=? AND destination_id=?
                                    AND port=? AND method=?""",
                path,
            ).fetchone()[0]
            slot = int(sample.observed_at.timestamp() // SLOT_SECONDS)
            voted = admit(db, path_id, sample, slot, now)
            db.execute(
                """INSERT INTO path_samples(path_id,agent_id,boot_id,seq,source_pod_uid,observed_at,
                          received_at,result,latency_ms,slot,voted) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    path_id,
                    *key,
                    sample.source_pod_uid,
                    observed,
                    utc_text(now),
                    sample.result,
                    sample.latency_ms,
                    slot,
                    voted,
                ),
            )
            if voted:
                evaluate(db, path_id, now)
        return {"result": "evaluated" if voted else "stored"}

    @router.get("/api/v1/path-state")
    def state():
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            now = clock()
            start, end = utc_text(now - WINDOW), utc_text(now)
            cutoff = utc_text(now - FRESHNESS)
            events = []
            open_events = {}
            for row in db.execute(f"""SELECT e.*, {PATH_FIELDS} FROM path_events e JOIN tcp_paths p USING(path_id)
                                      ORDER BY e.opened_at DESC,e.rowid DESC"""):
                event = dict(row)
                path_id = event.pop("path_id")
                if event["recovered_at"] is None:
                    open_events.setdefault(path_id, {})[event["rule_version"]] = event["event_id"]
                for field in ("opening_sample_ids", "recovery_sample_ids"):
                    event[field] = json.loads(event[field])
                events.append(event)
            paths = []
            for p in db.execute("SELECT * FROM tcp_paths ORDER BY source_id,destination_id,port,method"):
                item = dict(p)
                path_id = item.pop("path_id")
                latest = db.execute(
                    """SELECT * FROM path_samples WHERE path_id=? AND voted=1
                                       ORDER BY slot DESC LIMIT 1""",
                    (path_id,),
                ).fetchone()
                if latest is None:
                    latest = db.execute(
                        """SELECT * FROM path_samples WHERE path_id=?
                                           ORDER BY observed_at DESC,sample_id DESC LIMIT 1""",
                        (path_id,),
                    ).fetchone()
                active = open_events.get(path_id, {})
                status = path_status(latest, cutoff, active)
                item.update(
                    status=status,
                    open_event_ids=active,
                    sample_id=latest["sample_id"] if latest else None,
                    last_observed_at=latest["observed_at"] if latest else None,
                    result=latest["result"] if latest else None,
                    latency_ms=latest["latency_ms"] if latest else None,
                    source_pod_uid=latest["source_pod_uid"] if latest else None,
                )
                item.update(window_stats(db, path_id, start, end))
                paths.append(item)
        return {"paths": paths, "events": events, "window_start": start, "window_end": end}

    @router.get("/api/v1/path-history")
    def history(source_id: str | None = None, start: UtcTimestamp | None = None, end: UtcTimestamp | None = None):
        if start and end and start > end:
            raise HTTPException(422, "start must not follow end")
        cutoff = clock() - retention
        terms = ["s.observed_at>=?"]
        params = [utc_text(max(start, cutoff) if start else cutoff)]
        if end:
            terms.append("s.observed_at<?")
            params.append(utc_text(end))
        if source_id is not None:
            terms.append("p.source_id=?")
            params.append(source_id)
        with closing(connect()) as db:
            rows = db.execute(
                f"""SELECT {PATH_FIELDS},{SAMPLE_FIELDS} FROM path_samples s JOIN tcp_paths p USING(path_id)
                                  WHERE {" AND ".join(terms)} ORDER BY s.observed_at,s.sample_id""",
                params,
            ).fetchall()
        return {"samples": [dict(r) for r in rows]}

    return router

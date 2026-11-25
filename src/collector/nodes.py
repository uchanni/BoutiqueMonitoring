"""Read APIs for node liveness and frozen incident evidence."""

import json
from contextlib import closing

from fastapi import APIRouter, HTTPException

from src.collector.common import UtcTimestamp, utc_text
from src.detection.heartbeat import expire_nodes

SCHEMA = """
CREATE TABLE IF NOT EXISTS heartbeat_observations(
    sample_id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL UNIQUE REFERENCES resource_messages(id) ON DELETE CASCADE,
    accepted INTEGER
);
CREATE TABLE IF NOT EXISTS node_last_heartbeat(
    node_id TEXT PRIMARY KEY REFERENCES resource_nodes(node_id), sample TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS heartbeat_event_evidence(
    event_id TEXT PRIMARY KEY REFERENCES heartbeat_events(event_id) ON DELETE CASCADE,
    placement TEXT, affected TEXT, opening_heartbeat TEXT, recovery_heartbeats TEXT
);
CREATE INDEX IF NOT EXISTS heartbeat_history_time ON resource_messages(observed_at,id) WHERE kind='heartbeat';
-- Old messages contain both accepted and history-only Heartbeats with no saved disposition.
INSERT INTO heartbeat_observations(message_id)
    SELECT m.id FROM resource_messages m WHERE m.kind='heartbeat' AND NOT EXISTS
    (SELECT 1 FROM heartbeat_observations h WHERE h.message_id=m.id) ORDER BY m.id;
"""


def decode_event(row):
    event = dict(row)
    placement = json.loads(event.pop("placement") or "null")
    opening = json.loads(event.pop("opening_heartbeat") or "null")
    recovery = json.loads(event.pop("recovery_heartbeats") or "[]")
    event.update(
        placement_known=placement is not None,
        placement_snapshot=placement,
        placement_observed_at=placement["observed_at"] if placement else None,
        affected_services=json.loads(event.pop("affected") or "[]"),
        opening_heartbeat=opening,
        recovery_heartbeats=recovery,
        opening_sample_ids=[opening["sample_id"]] if opening else [],
        recovery_sample_ids=[s["sample_id"] for s in recovery],
        recovery_evidence_complete=len(recovery) == 2,
    )
    return event


def node_router(connect, clock, retention):
    router = APIRouter()

    @router.get("/api/v1/node-state")
    def state():
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            expire_nodes(db, clock())
            rows = db.execute("""SELECT n.node_id,n.status,n.last_heartbeat_at,n.recovery_count,h.sample
                                 FROM resource_nodes n LEFT JOIN node_last_heartbeat h USING(node_id)
                                 ORDER BY n.node_id""")
            nodes = []
            for row in rows:
                node = dict(row)
                node["last_heartbeat"] = json.loads(node.pop("sample") or "null")
                nodes.append(node)
            events = [
                decode_event(r)
                for r in db.execute(
                    """SELECT e.*,d.placement,d.affected,d.opening_heartbeat,d.recovery_heartbeats
                   FROM heartbeat_events e LEFT JOIN heartbeat_event_evidence d USING(event_id)
                   ORDER BY e.opened_at DESC,e.rowid DESC"""
                )
            ]
        return {"nodes": nodes, "events": events}

    @router.get("/api/v1/node-history")
    def history(node_id: str | None = None, start: UtcTimestamp | None = None, end: UtcTimestamp | None = None):
        if start and end and start > end:
            raise HTTPException(422, "start must not follow end")
        cutoff = clock() - retention
        conditions = ["m.kind='heartbeat'", "m.observed_at>=?"]
        params = [utc_text(max(start, cutoff) if start else cutoff)]
        if node_id is not None:
            conditions.append("m.node_id=?")
            params.append(node_id)
        if end:
            conditions.append("m.observed_at<?")
            params.append(utc_text(end))
        with closing(connect()) as db:
            rows = db.execute(
                f"""SELECT h.sample_id,h.accepted,m.agent_id,m.boot_id,m.seq,m.node_id,
                                         m.observed_at,m.received_at FROM resource_messages m
                                  JOIN heartbeat_observations h ON h.message_id=m.id
                                  WHERE {" AND ".join(conditions)} ORDER BY m.observed_at,h.sample_id""",
                params,
            )
            heartbeats = []
            for row in rows:
                sample = dict(row)
                if sample["accepted"] is not None:
                    sample["accepted"] = bool(sample["accepted"])
                heartbeats.append(sample)
        return {"heartbeats": heartbeats}

    return router

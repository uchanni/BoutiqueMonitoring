"""Container CPU extension to the node snapshot and its read APIs."""

import json
import math
from contextlib import closing
from datetime import timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_serializer

from src.collector import cpu_inventory
from src.collector.common import (
    Identifier,
    NativeTimestamp,
    UtcTimestamp,
    native_utc,
    utc_text,
)
from src.detection.cpu import (
    FRESHNESS,
    OPEN_COUNT,
    OPEN_PCT,
    RECOVER_COUNT,
    RECOVER_PCT,
    evaluate_cpu,
)


class ContainerCPU(BaseModel):
    model_config = ConfigDict(extra="forbid")
    namespace: Identifier
    service_id: Identifier
    pod_uid: Identifier
    pod_name: Identifier
    container_name: Identifier
    container_started_at: NativeTimestamp | None
    cpu_observed_at: NativeTimestamp | None
    cpu_cores: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] | None
    cpu_limit_cores: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] | None


    @field_serializer("container_started_at", "cpu_observed_at", when_used="json")
    def timestamp_digest_form(self, value):
        # Match the existing Pydantic UTC encoding for whole seconds.
        return value[:-8] + "Z" if value and value.endswith(".000000Z") else value


SCHEMA = """
CREATE TABLE IF NOT EXISTS cpu_samples(
    sample_id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL REFERENCES resource_messages(id) ON DELETE CASCADE,
    namespace TEXT NOT NULL, service_id TEXT NOT NULL, pod_uid TEXT NOT NULL, pod_name TEXT NOT NULL,
    container_name TEXT NOT NULL, container_started_at TEXT, cpu_observed_at TEXT,
    cpu_cores REAL, cpu_limit_cores REAL, utilization_pct REAL,
    status TEXT NOT NULL DEFAULT 'UNKNOWN', voted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS cpu_msg ON cpu_samples(message_id);
CREATE INDEX IF NOT EXISTS cpu_service ON cpu_samples(service_id,message_id);
CREATE TABLE IF NOT EXISTS cpu_tracks(
    node_id TEXT NOT NULL, namespace TEXT NOT NULL, pod_uid TEXT NOT NULL, container_name TEXT NOT NULL,
    instance_start TEXT, watermark TEXT, message_id INTEGER NOT NULL,
    poll_at TEXT NOT NULL, agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, limit_cores REAL, pending TEXT NOT NULL,
    PRIMARY KEY(node_id,namespace,pod_uid,container_name)
);
CREATE INDEX IF NOT EXISTS cpu_track_poll ON cpu_tracks(poll_at);
CREATE TABLE IF NOT EXISTS cpu_events(
    event_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, namespace TEXT NOT NULL, pod_uid TEXT NOT NULL,
    container_name TEXT NOT NULL, container_started_at TEXT NOT NULL, service_id TEXT NOT NULL,
    opened_at TEXT NOT NULL, last_observed_at TEXT NOT NULL, recovered_at TEXT, severity TEXT NOT NULL,
    rule_version TEXT NOT NULL, opening_sample_ids TEXT NOT NULL, recovery_sample_ids TEXT NOT NULL DEFAULT '[]',
    last_sample_id INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS cpu_open_instance ON cpu_events(
    node_id,namespace,pod_uid,container_name,container_started_at) WHERE recovered_at IS NULL;
"""


def save_cpu(db, message, message_id, previous_snapshot, advanced, now):
    node_status = db.execute("SELECT status FROM resource_nodes WHERE node_id=?", (message.node_id,)).fetchone()[0]
    for row in message.container_cpu:
        pct = None
        if row.cpu_cores is not None and row.cpu_limit_cores and row.cpu_observed_at is not None:
            value = float(100 * Decimal(str(row.cpu_cores)) / Decimal(str(row.cpu_limit_cores)))
            pct = value if math.isfinite(value) else None
        saved = db.execute("""INSERT INTO cpu_samples(message_id,namespace,service_id,pod_uid,pod_name,
                              container_name,container_started_at,cpu_observed_at,cpu_cores,cpu_limit_cores,
                              utilization_pct) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                           (message_id, row.namespace, row.service_id, row.pod_uid, row.pod_name,
                            row.container_name, row.container_started_at,
                            row.cpu_observed_at,
                            row.cpu_cores, row.cpu_limit_cores, pct))
        if advanced and not db.execute("SELECT 1 FROM cpu_replacements WHERE old_uid=? LIMIT 1", (row.pod_uid,)).fetchone():
            evaluate_cpu(db, message, message_id, previous_snapshot, row, saved.lastrowid, pct, now, node_status)


READ_FIELDS = """s.sample_id,s.namespace,s.service_id,s.pod_uid,s.pod_name,s.container_name,
                 s.container_started_at,s.cpu_observed_at,s.cpu_cores,s.cpu_limit_cores,s.utilization_pct,
                 m.node_id,m.observed_at,m.received_at,m.agent_id,m.boot_id,m.seq"""


def current_containers(db, now, measurement_max_age=FRESHNESS):
    heartbeat_cutoff = utc_text(now - FRESHNESS)
    cutoff = utc_text(now - measurement_max_age)
    return db.execute(f"""SELECT {READ_FIELDS}, CASE WHEN n.status='SUSPECTED' OR n.boot_id!=m.boot_id
                    OR n.agent_id!=m.agent_id OR n.last_heartbeat_at<=? OR m.observed_at<=? OR rtrim(s.cpu_observed_at,'Z')<=rtrim(?,'Z') THEN 'UNKNOWN'
                    ELSE s.status END AS status FROM resource_nodes n
                    JOIN resource_messages m ON m.id=n.latest_snapshot JOIN cpu_samples s ON s.message_id=m.id
                    WHERE NOT EXISTS (SELECT 1 FROM cpu_replacements WHERE old_uid=s.pod_uid)
                    ORDER BY s.namespace,s.service_id,s.pod_uid,s.container_name""", (heartbeat_cutoff, cutoff, native_utc(cutoff))).fetchall()


def cpu_router(connect, clock, retention: timedelta):
    router = APIRouter()

    @router.get("/api/v1/cpu-state")
    def cpu_state():
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            rows = current_containers(db, clock())
            events = [dict(r) for r in db.execute("SELECT * FROM cpu_events ORDER BY opened_at DESC,rowid DESC")]
            for event in events:
                event.update(cpu_inventory.closure(db,event))
        for event in events:
            for field in ("opening_sample_ids","recovery_sample_ids"):
                event[field] = json.loads(event[field])
            event.update(open_threshold_pct=OPEN_PCT, open_required=OPEN_COUNT,
                         recovery_threshold_pct=RECOVER_PCT, recovery_required=RECOVER_COUNT)
        return {"containers": [dict(r) for r in rows], "events": events}

    @router.get("/api/v1/cpu-history")
    def cpu_history(service_id: str | None = None, start: UtcTimestamp | None = None, end: UtcTimestamp | None = None):
        if start and end and start > end:
            raise HTTPException(422, "start must not follow end")
        cutoff = clock() - retention
        clauses = ["m.observed_at>=?"]
        params = [utc_text(max(start, cutoff) if start else cutoff)]
        if end:
            clauses.append("m.observed_at<?")
            params.append(utc_text(end))
        if service_id is not None:
            clauses.append("s.service_id=?")
            params.append(service_id)
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            rows = db.execute(f"""SELECT {READ_FIELDS},s.voted FROM cpu_samples s JOIN resource_messages m
                                  ON m.id=s.message_id WHERE {' AND '.join(clauses)}
                                  ORDER BY m.observed_at,m.id,s.sample_id""", params).fetchall()
            replacements = []
            for event in db.execute("""SELECT e.* FROM cpu_events e JOIN cpu_replacements r USING(event_id)
                    WHERE recovered_at>=? AND (? IS NULL OR recovered_at<?) AND (? IS NULL OR service_id=?)
                    ORDER BY recovered_at,event_id""",
                    (params[0],utc_text(end) if end else None,utc_text(end) if end else None,service_id,service_id)):
                replacements.append({k:event[k] for k in ("event_id","service_id","pod_uid","recovered_at")} |
                                    cpu_inventory.closure(db,event))
        return {"samples": [dict(r) for r in rows], "replacements":replacements}

    return router

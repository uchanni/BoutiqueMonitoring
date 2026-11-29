"""Availability reads and writes for the ten release catalog services."""

from contextlib import closing
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from src.agent.service_catalog import SERVICES
from src.collector.common import RETENTION, Count, Identifier, UtcTimestamp, utc_text
from src.collector.cpu import current_containers
from src.collector.paths import WINDOW, path_status, probe_stats
from src.collector.product import product_state
from src.collector.trends import service_trends
from src.detection.payment import (
    PAYMENT,
    SLOT_SECONDS,
    STALE_SECONDS,
    apply_vote,
    classify,
)


class PaymentSample(BaseModel):
    agent_id: Identifier
    boot_id: Identifier
    seq: Count
    source_id: Identifier
    observed_at: UtcTimestamp
    ready_endpoints: Count | None
    probe_result: Literal["success", "error", "timeout", "unknown"]
    latency_ms: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] | None


class ServiceSample(PaymentSample):
    service_id: Identifier

    @model_validator(mode="after")
    def consistent_latency(self):
        if (self.probe_result == "success") != (self.latency_ms is not None):
            raise ValueError("only successful service probes carry a measured latency_ms")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS service_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT, service_id TEXT NOT NULL,
    agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL, source_id TEXT NOT NULL,
    observed_at TEXT NOT NULL, received_at TEXT NOT NULL, ready_endpoints INTEGER,
    probe_result TEXT NOT NULL, latency_ms REAL, slot INTEGER NOT NULL, voted INTEGER NOT NULL,
    UNIQUE(agent_id,boot_id,seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS service_vote ON service_samples(service_id,source_id,slot) WHERE voted=1;
CREATE INDEX IF NOT EXISTS service_boot ON service_samples(service_id,source_id,agent_id,boot_id) WHERE voted=1;
CREATE INDEX IF NOT EXISTS service_stats_time ON service_samples(service_id,source_id,observed_at);
CREATE INDEX IF NOT EXISTS payment_stats_time ON samples(source_id,observed_at);
CREATE INDEX IF NOT EXISTS payment_expiry ON samples(observed_at);
CREATE INDEX IF NOT EXISTS payment_event_expiry ON events(recovered_at);
-- SQLite checks every referencing foreign key for each expired sample deletion.
CREATE INDEX IF NOT EXISTS payment_first_bad_ref ON events(first_bad_sample);
CREATE INDEX IF NOT EXISTS payment_opening_ref ON events(opening_sample);
CREATE INDEX IF NOT EXISTS payment_last_bad_ref ON events(last_bad_sample);
CREATE INDEX IF NOT EXISTS payment_recovery_ref ON events(recovery_sample);
-- Legacy samples.id is INTEGER PRIMARY KEY. Its largest row may be pruned.
CREATE TABLE IF NOT EXISTS payment_sample_watermark (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), last_id INTEGER NOT NULL
);
CREATE TRIGGER IF NOT EXISTS payment_track_sample_id AFTER INSERT ON samples
BEGIN
    UPDATE payment_sample_watermark SET last_id=max(last_id,NEW.id) WHERE singleton=1;
END;
INSERT INTO payment_sample_watermark(singleton,last_id)
    VALUES (1,coalesce((SELECT max(id) FROM samples),0))
    ON CONFLICT(singleton) DO UPDATE SET last_id=max(last_id,excluded.last_id);
CREATE INDEX IF NOT EXISTS service_expiry ON service_samples(observed_at);
CREATE TABLE IF NOT EXISTS service_events (
    event_id TEXT PRIMARY KEY, service_id TEXT NOT NULL, severity TEXT NOT NULL, rule_version TEXT NOT NULL,
    reason TEXT NOT NULL, opened_at TEXT NOT NULL, recovered_at TEXT,
    first_bad_sample INTEGER NOT NULL, opening_sample INTEGER NOT NULL,
    last_bad_sample INTEGER NOT NULL, recovery_sample INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS service_one_open ON service_events(service_id) WHERE recovered_at IS NULL;
CREATE INDEX IF NOT EXISTS service_events_expiry ON service_events(recovered_at);
CREATE VIEW IF NOT EXISTS availability_samples AS
    SELECT 'paymentservice' AS service_id,id,agent_id,boot_id,seq,source_id,observed_at,received_at,
           ready_endpoints,probe_result,latency_ms,slot,voted FROM samples
    UNION ALL
    SELECT service_id,id,agent_id,boot_id,seq,source_id,observed_at,received_at,
           ready_endpoints,probe_result,latency_ms,slot,voted FROM service_samples;
"""

FIELDS = """id AS sample_id,agent_id,boot_id,seq,source_id,observed_at,received_at,
            ready_endpoints,probe_result,latency_ms,voted"""


def prune(db, cutoff):
    # The caller holds a single write transaction. Both schemas store four
    # explicit references. Two additional witnesses occupy the preceding voted
    # slot of the opening and recovery anchors respectively.
    for events, samples in (("events", "samples"), ("service_events", "service_samples")):
        stream = ""
        if samples == "service_samples":
            stream = """AND anchor.service_id=e.service_id AND prior.service_id=e.service_id
                        AND prior.agent_id=anchor.agent_id AND prior.boot_id=anchor.boot_id"""
        db.execute(f"DELETE FROM {events} WHERE recovered_at < ?", (cutoff,))
        db.execute(
            f"""WITH protected(id) AS (
                   SELECT first_bad_sample FROM {events}
                   UNION ALL SELECT opening_sample FROM {events}
                   UNION ALL SELECT last_bad_sample FROM {events}
                   UNION ALL SELECT recovery_sample FROM {events} WHERE recovery_sample IS NOT NULL
                   UNION ALL
                   SELECT prior.id FROM {events} e JOIN {samples} anchor ON anchor.id=e.opening_sample
                       JOIN {samples} prior ON prior.source_id=anchor.source_id AND prior.slot=anchor.slot-1
                       WHERE prior.voted=1 AND prior.ready_endpoints=0 AND prior.probe_result IN ('timeout','error')
                       {stream}
                   UNION ALL
                   SELECT prior.id FROM {events} e JOIN {samples} anchor ON anchor.id=e.recovery_sample
                       JOIN {samples} prior ON prior.source_id=anchor.source_id AND prior.slot=anchor.slot-1
                       WHERE prior.voted=1 AND prior.ready_endpoints>=1 AND prior.probe_result='success'
                       {stream}
               )
               DELETE FROM {samples} WHERE observed_at < ? AND id NOT IN (SELECT id FROM protected)""",
            (cutoff,),
        )


def ingest(connect, clock, source, service_id, sample):
    if service_id not in SERVICES:
        raise HTTPException(422, "unknown availability service")
    key = (sample.agent_id, sample.boot_id, sample.seq)
    observed = utc_text(sample.observed_at)
    payload = (sample.source_id, observed, sample.ready_endpoints, sample.probe_result, sample.latency_ms)
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute(
            """SELECT service_id,source_id,observed_at,ready_endpoints,probe_result,latency_ms
                              FROM availability_samples WHERE agent_id=? AND boot_id=? AND seq=?""",
            key,
        ).fetchone()
        if prior:
            if tuple(prior) != (service_id, *payload):
                raise HTTPException(409, "different payload for existing (agent_id, boot_id, seq)")
            return {"result": "duplicate"}
        now = clock()
        age = (now - sample.observed_at).total_seconds()
        if age < -SLOT_SECONDS:
            raise HTTPException(422, "observed_at is more than one slot ahead of collector time")
        if age > RETENTION.total_seconds():
            return {"result": "expired"}
        slot = int(sample.observed_at.timestamp() // SLOT_SECONDS)
        # These two fixed table choices keep the historical E2 tables (and readers) payment-only.
        payment = service_id == PAYMENT
        table = "samples" if payment else "service_samples"
        scope = "" if payment else " AND service_id=?"
        service_params = () if payment else (service_id,)
        previous = db.execute(
            f"""SELECT slot,agent_id,boot_id,seq FROM {table} WHERE source_id=?{scope}
                                  AND voted=1 ORDER BY slot DESC LIMIT 1""",
            (source, *service_params),
        ).fetchone()
        voted = sample.source_id == source and age < STALE_SECONDS and (not previous or slot > previous["slot"])
        if voted and previous and not payment:
            if (previous["agent_id"], previous["boot_id"]) == (sample.agent_id, sample.boot_id):
                voted = sample.seq > previous["seq"]
            else:
                voted = not db.execute(
                    """SELECT 1 FROM service_samples WHERE service_id=? AND source_id=?
                    AND agent_id=? AND boot_id=? AND voted=1 LIMIT 1""",
                    (service_id, source, sample.agent_id, sample.boot_id),
                ).fetchone()
        received = utc_text(now)
        # Both high-water marks survive pruning, including when both tables become empty.
        next_id_sql = """SELECT max((SELECT last_id FROM payment_sample_watermark WHERE singleton=1),
                            coalesce((SELECT seq FROM sqlite_sequence WHERE name='service_samples'),0)) + 1"""
        sample_id = db.execute(next_id_sql).fetchone()[0]
        service_column = "" if payment else ",service_id"
        marker = "" if payment else ",?"
        saved = db.execute(
            f"""INSERT INTO {table}(id,agent_id,boot_id,seq,source_id,observed_at,
                             ready_endpoints,probe_result,latency_ms,received_at,slot,voted{service_column})
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?{marker})""",
            (sample_id, *key, *payload, received, slot, voted, *service_params),
        )
        if voted:
            apply_vote(db, saved.lastrowid, source, received, service_id, SERVICES[service_id][0])
    return {"result": "evaluated" if voted else "stored"}


def current_warnings(db, now):
    warnings = {svc: [] for svc in SERVICES}
    # Reuse the CPU read model (current Pod, container boot and Heartbeat) and additionally
    # enforce the summary's 15-second bound on native/container and envelope observations.
    max_age = timedelta(seconds=STALE_SECONDS)
    cutoff = utc_text(now - max_age)
    identity = ("node_id", "namespace", "pod_uid", "container_name", "container_started_at")
    cpu_events = {
        tuple(row[k] for k in identity): row
        for row in db.execute("SELECT * FROM cpu_events WHERE recovered_at IS NULL")
    }
    for row in current_containers(db, now, measurement_max_age=max_age):
        event = cpu_events.get(tuple(row[k] for k in identity))
        if event and row["status"] == "WARN" and row["service_id"] in warnings:
            warnings[row["service_id"]].append(
                {
                    "kind": "cpu",
                    "rule_version": event["rule_version"],
                    "event_id": event["event_id"],
                    "sample_id": row["sample_id"],
                    "node_id": row["node_id"],
                    "pod_uid": row["pod_uid"],
                    "container_name": row["container_name"],
                    "cpu_observed_at": row["cpu_observed_at"],
                    "utilization_pct": row["utilization_pct"],
                    "reason": f"{row['pod_name']}/{row['container_name']} CPU 과부하",
                }
            )
    open_paths = db.execute("""SELECT p.*,e.rule_version,e.event_id FROM tcp_paths p JOIN path_events e USING(path_id)
                             WHERE e.recovered_at IS NULL ORDER BY p.path_id,e.rule_version""")
    for path in open_paths:
        latest = db.execute(
            """SELECT * FROM path_samples WHERE path_id=? AND voted=1 ORDER BY slot DESC LIMIT 1""",
            (path["path_id"],),
        ).fetchone()
        path_state = path_status(latest, cutoff, {path["rule_version"]})
        if path_state in ("WARN", "FAILED"):
            evidence = {
                "kind": "path",
                "rule_version": path["rule_version"],
                "event_id": path["event_id"],
                "sample_id": latest["sample_id"],
                "source_pod_uid": latest["source_pod_uid"],
                "source_id": path["source_id"],
                "destination_id": path["destination_id"],
                "port": path["port"],
                "method": path["method"],
                "observed_at": latest["observed_at"],
                "result": latest["result"],
                "latency_ms": latest["latency_ms"],
                "status": path_state,
                "reason": f"{path['source_id']} → {path['destination_id']} 경로 이상",
            }
            for svc in {path["source_id"], path["destination_id"]} & warnings.keys():
                warnings[svc].append(evidence)
    return warnings


def latest_sample(db, service_id, source):
    # Query the base table directly so SQLite can stop at the first indexed slot
    # instead of sorting a week of raw rows from the union view for every card.
    payment = service_id == PAYMENT
    table = "samples" if payment else "service_samples"
    scope = "source_id=?" if payment else "source_id=? AND service_id=?"
    args = (service_id, source) if payment else (service_id, source, service_id)
    query = f"SELECT ? AS service_id,{FIELDS} FROM {table} WHERE {scope}"
    row = db.execute(query + " AND voted=1 ORDER BY slot DESC LIMIT 1", args).fetchone()
    if row is None:
        row = db.execute(query + " ORDER BY observed_at DESC,id DESC LIMIT 1", args).fetchone()
    return row


def service_router(connect, clock, source):
    router = APIRouter()

    @router.post("/api/v1/service-samples")
    def write_service(sample: ServiceSample):
        if sample.service_id == PAYMENT:
            raise HTTPException(422, "send paymentservice to /api/v1/payment-samples")
        return ingest(connect, clock, source, sample.service_id, sample)

    @router.get("/api/v1/services/summary")
    def summary():
        counts = dict.fromkeys(("UP", "WARN", "DOWN", "UNKNOWN"), 0)
        services = []
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            now = clock()
            generated = utc_text(now)
            start = utc_text(now - WINDOW)
            cutoff = utc_text(now - timedelta(seconds=STALE_SECONDS))
            warnings = current_warnings(db, now)
            events = {
                row["service_id"]: row
                for row in db.execute(
                    """SELECT 'paymentservice' AS service_id,event_id,rule_version,reason FROM events WHERE recovered_at IS NULL
                   UNION ALL SELECT service_id,event_id,rule_version,reason FROM service_events WHERE recovered_at IS NULL"""
                )
            }
            for service_id, (method, port) in SERVICES.items():
                args = (service_id, source)
                sample = latest_sample(db, service_id, source)
                event = events.get(service_id)
                status, reason = "UNKNOWN", "독립 점검 표본 없음"
                if sample is not None:
                    signal = classify(sample["ready_endpoints"], sample["probe_result"])
                    if not sample["voted"] or sample["observed_at"] <= cutoff:
                        reason = "최근 15초 내 유효 점검 없음"
                    elif signal == "unknown":
                        reason = "Ready 수와 점검 결과로 가용성 확인 불가"
                    elif event:
                        status, reason = "DOWN", event["reason"]
                        if signal == "good":
                            reason += " · 복구 확인 1/2회"
                    elif signal == "bad":
                        reason = "중단 판정에 필요한 연속 실패 3회 미충족"
                    elif warnings[service_id]:
                        status, reason = (
                            "WARN",
                            " / ".join(dict.fromkeys(w["reason"] for w in warnings[service_id])),
                        )
                    else:
                        status, reason = "UP", f"Ready {sample['ready_endpoints']}개, {method.upper()} 점검 성공"
                stats = probe_stats(
                    db.execute(
                        """SELECT probe_result AS result,latency_ms FROM availability_samples
                    WHERE service_id=? AND source_id=? AND observed_at>? AND observed_at<=?""",
                        (*args, start, generated),
                    )
                )
                counts[status] += 1
                services.append(
                    dict(
                        service_id=service_id,
                        status=status,
                        reason=reason,
                        method=method,
                        port=port,
                        source_id=source,
                        last_observed_at=sample["observed_at"] if sample else None,
                        event_id=event["event_id"] if event else None,
                        rule_version=event["rule_version"] if event else None,
                        warnings=warnings[service_id],
                        sample=dict(sample) if sample else None,
                        **stats,
                    )
                )
            product = product_state(db, now)
        return {
            "generated_at": generated,
            "window_start": start,
            "window_end": generated,
            "counts": counts,
            "services": services,
            "product_check": product,
        }

    @router.get("/api/v1/services/{service_id}/trends")
    def trends(service_id: str):
        if service_id not in SERVICES:
            raise HTTPException(404, "unknown availability service")
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            return service_trends(db, service_id, source, clock())

    @router.get("/api/v1/services/{service_id}/samples/{sample_id}")
    def detail(service_id: str, sample_id: Annotated[int, Field(ge=1, le=2**63 - 1)]):
        with closing(connect()) as db:
            row = db.execute(
                f"SELECT service_id,{FIELDS} FROM availability_samples WHERE service_id=? AND id=?",
                (service_id, sample_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "service sample not found")
        return dict(row)

    return router

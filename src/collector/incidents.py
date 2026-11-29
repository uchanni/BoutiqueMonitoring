"""Operator incident feed from detector-owned events and their original evidence."""

import json
from contextlib import closing
from datetime import datetime
from typing import Literal

from fastapi import APIRouter

from src.agent.service_catalog import SERVICES
from src.collector import cpu_inventory
from src.collector.common import RETENTION, utc_text
from src.collector.nodes import decode_event
from src.detection.cpu import OPEN_PCT, RECOVER_PCT
from src.detection.heartbeat import TIMEOUT
from src.detection.path import FAILURE_RULE, THRESHOLD_MS
from src.detection.payment import PAYMENT, classify

Kind = Literal["availability", "cpu", "path", "node"]
EVENT_TABLES = {
    "events": "availability",
    "service_events": "availability",
    "cpu_events": "cpu",
    "path_events": "path",
    "heartbeat_events": "node",
}


def number(value):
    rounded = round(value, 3)
    # Keep sub-millisecond threshold crossings and small nonzero values visible.
    if rounded != value and rounded in (0, OPEN_PCT, RECOVER_PCT, THRESHOLD_MS):
        return str(value)
    return str(rounded).removesuffix(".0")


def evidence(condition, sample_ids, observations, expected):
    summary = condition
    if observations:
        summary += " · " + ", ".join(observations)
    if len(observations) < expected:
        summary += f" · 근거 표본 {len(observations)}/{expected}건 확인, 나머지 원자료 결측"
    return {"summary": summary, "sample_ids": sample_ids}


def availability_phase(db, event, service, recovery):
    # Legacy E2 stores the first and last opening IDs, but only the last recovery ID.
    # The voted source/slot index uniquely identifies an intervening or preceding vote.
    anchor_id = event["recovery_sample" if recovery else "opening_sample"]
    first_id = None if recovery else event["first_bad_sample"]
    expected = 2 if recovery else 3
    ids = [None] * expected
    ids[-1] = anchor_id
    if not recovery:
        ids[0] = first_id
    base = "SELECT * FROM availability_samples WHERE service_id=?"
    anchor = db.execute(base + " AND id=?", (service, anchor_id)).fetchone()
    rows = {}
    if anchor and anchor["voted"]:
        votes = db.execute(
            base + " AND source_id=? AND voted=1 AND slot BETWEEN ? AND ? ORDER BY slot",
            (service, anchor["source_id"], anchor["slot"] - expected + 1, anchor["slot"]),
        )
        for vote in votes:
            pos = vote["slot"] - anchor["slot"] + expected - 1
            if ids[pos] is not None and ids[pos] != vote["id"]:
                continue
            if classify(vote["ready_endpoints"], vote["probe_result"]) != ("good" if recovery else "bad"):
                continue
            if service != PAYMENT and (vote["agent_id"], vote["boot_id"]) != (
                anchor["agent_id"],
                anchor["boot_id"],
            ):
                continue
            ids[pos] = vote["id"]
            rows[vote["id"]] = vote
    # References may outlive adjacent votes. Retain an independently stored anchor.
    for sample_id in ids:
        if sample_id is not None and sample_id not in rows:
            row = db.execute(base + " AND id=?", (service, sample_id)).fetchone()
            if row:
                rows[sample_id] = row
    ids = [i for i in ids if i is not None]
    observations = [f"Ready {rows[i]['ready_endpoints']} / {rows[i]['probe_result']}" for i in ids if i in rows]
    method = SERVICES[service][0].upper()
    condition = (
        f"복구 기준 · 5초 주기 2회 연속 Ready ≥1개 및 {method} 성공"
        if recovery
        else f"중단 기준 · 5초 주기 3회 연속 Ready 0개 및 {method} 오류 또는 Timeout"
    )
    if rows:
        condition += f" · 출발지 {next(iter(rows.values()))['source_id']}"
    return evidence(condition, ids, observations, expected)


def rule_phase(db, event, kind, recovery):
    ids = json.loads(event["recovery_sample_ids" if recovery else "opening_sample_ids"] or "[]")
    placeholders = ",".join("?" for _ in ids)
    count = 2 if recovery else 3
    if kind == "cpu":
        condition = (
            f"CPU limit 대비 사용률 {RECOVER_PCT}% 미만 2회 연속"
            if recovery
            else f"CPU limit 대비 사용률 {OPEN_PCT}% 이상 3회 연속"
        )
        rows = db.execute(
            f"""SELECT sample_id,utilization_pct FROM cpu_samples WHERE pod_uid=?
                              AND container_name=? AND sample_id IN ({placeholders})""",
            (event["pod_uid"], event["container_name"], *ids),
        )
        measured = {
            r["sample_id"]: number(r["utilization_pct"]) + "%" for r in rows if r["utilization_pct"] is not None
        }
    else:
        threshold = number(event["threshold_ms"])
        condition = f"TCP 성공 지연 {threshold} ms 이하 2회 연속"
        if not recovery:
            condition = (
                "TCP 오류 또는 Timeout 3회 연속"
                if event["rule_version"] == FAILURE_RULE
                else f"TCP 성공 지연 {threshold} ms 초과 3회 연속"
            )
        rows = db.execute(
            f"""SELECT sample_id,result,latency_ms FROM path_samples WHERE path_id=?
                              AND sample_id IN ({placeholders})""",
            (event["path_id"], *ids),
        )
        measured = {
            r["sample_id"]: f"{number(r['latency_ms'])} ms"
            if r["result"] == "success" and r["latency_ms"] is not None
            else r["result"]
            for r in rows
        }
    condition = ("복구 기준 · " if recovery else "발생 기준 · ") + condition
    return evidence(condition, ids, [measured[i] for i in ids if i in measured], count)


def node_phases(event):
    affected = sorted(
        {
            r["service_id"]
            for r in event["affected_services"]
            if r["namespace"] == "boutique" and r["service_id"] in SERVICES
        }
    )
    if event["placement_known"]:
        placement = "발생 시 배치 " + (", ".join(affected) or "대상 서비스 없음")
    else:
        affected = []
        placement = "발생 시 배치 기록 결측"
    gap = (
        datetime.fromisoformat(event["opened_at"]) - datetime.fromisoformat(event["last_heartbeat_at"])
    ).total_seconds()
    condition = f"Suspected · 마지막 Heartbeat 수신 후 {number(gap)}초 경과 (기준 {int(TIMEOUT.total_seconds())}초 이상) · {placement}"
    hb = event["opening_heartbeat"]
    opening = evidence(
        condition, event["opening_sample_ids"], [f"마지막 수신 {hb['received_at']}"] if hb else [], 1
    )
    recovery = None
    if event["recovered_at"]:
        recovery = evidence(
            "복구 기준 · 서로 다른 유효 Heartbeat 2회 연속 수신",
            event["recovery_sample_ids"],
            [h["received_at"] for h in event["recovery_heartbeats"]],
            2,
        )
    return affected, opening, recovery


def describe(db, key):
    table = key["origin"]
    kind = EVENT_TABLES[table]
    event_id = key["event_id"]
    if kind == "node":
        event = decode_event(
            db.execute(
                """SELECT e.*,d.placement,d.affected,d.opening_heartbeat,d.recovery_heartbeats
                    FROM heartbeat_events e LEFT JOIN heartbeat_event_evidence d USING(event_id) WHERE event_id=?""",
                (event_id,),
            ).fetchone()
        )
        target = event["node_id"]
        services, opening, recovery = node_phases(event)
    else:
        event = db.execute(f"SELECT * FROM {table} WHERE event_id=?", (event_id,)).fetchone()
        if kind == "availability":
            target = PAYMENT if table == "events" else event["service_id"]
            services = [target]
            opening = availability_phase(db, event, target, False)
            recovery = availability_phase(db, event, target, True) if event["recovered_at"] else None
        else:
            if kind == "path":
                path = db.execute("SELECT * FROM tcp_paths WHERE path_id=?", (event["path_id"],)).fetchone()
                target = f"{path['source_id']} → {path['destination_id']}:{path['port']} (TCP)"
                services = list(
                    dict.fromkeys(s for s in (path["source_id"], path["destination_id"]) if s in SERVICES)
                )
            else:
                target = f"{event['service_id']} · {event['pod_uid']}/{event['container_name']}"
                services = [event["service_id"]]
            opening = rule_phase(db, event, kind, False)
            recovery = rule_phase(db, event, kind, True) if event["recovered_at"] else None
    closure = cpu_inventory.closure(db,event) if kind == "cpu" else {}
    if closure.get("closure_reason") == "pod_replaced":
        recovery = {"summary": closure["closure_summary"], "sample_ids": []}
    return {
        **closure,
        "event_id": event_id,
        "kind": kind,
        "severity": event["severity"],
        "target": target,
        "service_ids": services,
        "opened_at": event["opened_at"],
        "recovered_at": event["recovered_at"],
        "rule_version": event["rule_version"],
        "opening": opening,
        "recovery": recovery,
    }


def incident_router(connect, clock):
    router = APIRouter()

    @router.get("/api/v1/incidents")
    def incidents(kind: Kind | None = None):
        catalog = " UNION ALL ".join(
            f"SELECT '{table}' AS origin,event_id,opened_at,recovered_at FROM {table}"
            for table, k in EVENT_TABLES.items()
            if kind is None or kind == k
        )
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            now = clock()
            generated = utc_text(now)
            opened = db.execute(f"""SELECT * FROM ({catalog}) WHERE recovered_at IS NULL
                                    ORDER BY opened_at DESC,event_id""").fetchall()
            recovered = db.execute(
                f"""SELECT *, count(*) OVER () AS total FROM ({catalog})
                                       WHERE recovered_at BETWEEN ? AND ?
                                       ORDER BY recovered_at DESC,event_id LIMIT 10""",
                (utc_text(now - RETENTION), generated),
            ).fetchall()
            return {
                "generated_at": generated,
                "open_count": len(opened),
                "recovered_count": recovered[0]["total"] if recovered else 0,
                "open": [describe(db, r) for r in opened],
                "recent_recovered": [describe(db, r) for r in recovered],
            }

    return router

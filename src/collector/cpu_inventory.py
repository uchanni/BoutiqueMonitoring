"""Close an old container incident using a complete, fresh Kubernetes PodList."""

import json
from datetime import timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, model_validator

from src.collector.common import Identifier, UtcTimestamp, utc_text
from src.detection.cpu import FRESHNESS


class InventoryPod(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pod_uid: Identifier
    pod_name: Identifier
    service_id: Identifier | None
    node_id: Identifier | None
    phase: Identifier
    terminating: StrictBool
    container_names: list[Identifier]
    created_at: UtcTimestamp | None = None


class Inventory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    namespace: Literal["boutique"]
    resource_version: Identifier
    observed_at: UtcTimestamp
    pods: list[InventoryPod]

    @model_validator(mode="after")
    def unique_uids(self):
        if len({p.pod_uid for p in self.pods}) != len(self.pods):
            raise ValueError("duplicate inventory Pod UID")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS cpu_inventory_clock(namespace TEXT PRIMARY KEY, observed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cpu_replacements(
    event_id TEXT PRIMARY KEY REFERENCES cpu_events(event_id) ON DELETE CASCADE,
    old_uid TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS cpu_replaced_uid ON cpu_replacements(old_uid);
"""


def reconcile(db, msg, message_id, now):
    inv = msg.pod_inventory
    if not inv or not now - FRESHNESS < inv.observed_at <= min(now, msg.observed_at) + timedelta(seconds=5):
        return
    observer = db.execute(
        "SELECT status,hb_seq,last_heartbeat_at FROM resource_nodes WHERE node_id=?", (msg.node_id,)
    ).fetchone()
    if (
        observer["status"] != "HEALTHY"
        or observer["hb_seq"] is None
        or observer["last_heartbeat_at"] <= utc_text(now - FRESHNESS)
    ):
        return
    at = utc_text(inv.observed_at)
    changed = db.execute(
        """INSERT INTO cpu_inventory_clock VALUES (?,?) ON CONFLICT(namespace)
        DO UPDATE SET observed_at=excluded.observed_at WHERE excluded.observed_at>observed_at""",
        (inv.namespace, at),
    )
    if not changed.rowcount:
        return
    observed_uids = {p.pod_uid for p in inv.pods}
    local_uids = {r.pod_uid for r in (*msg.resources, *msg.container_cpu) if r.pod_uid}
    events = db.execute(
        """SELECT * FROM cpu_events WHERE namespace=? AND recovered_at IS NULL""", (inv.namespace,)
    ).fetchall()
    for event in events:
        matched = [
            p
            for p in inv.pods
            if p.service_id == event["service_id"] and event["container_name"] in p.container_names
        ]
        if event["pod_uid"] in observed_uids or event["pod_uid"] in local_uids:
            continue
        if at <= event["opened_at"] or at[:-1] <= event["last_observed_at"][:-1]:
            continue
        candidates = [
            p
            for p in matched
            if p.node_id
            and p.phase == "Running"
            and not p.terminating
            and p.created_at
            and event["opened_at"] < utc_text(p.created_at) <= at
        ]
        if len(candidates) != 1:
            continue
        new = candidates[0]
        proof = {
            "old_pod_uid": event["pod_uid"],
            "replacement_pod_uid": new.pod_uid,
            "replacement_node_id": new.node_id,
            "replacement_pod_name": new.pod_name,
            "inventory_observed_at": at,
            "namespace": inv.namespace,
            "resource_version": inv.resource_version,
            "inventory_pod_uids": sorted(observed_uids),
            "replacement_pod": new.model_dump(mode="json"),
            "received_at": utc_text(now),
            "message_id": message_id,
            "agent_id": msg.agent_id,
            "boot_id": msg.boot_id,
            "seq": msg.seq,
            "observer_node_id": msg.node_id,
            "replacement_created_at": utc_text(new.created_at),
        }
        db.execute(
            "INSERT INTO cpu_replacements VALUES (?,?,?)",
            (event["event_id"], event["pod_uid"], json.dumps(proof)),
        )
        db.execute("UPDATE cpu_events SET recovered_at=? WHERE event_id=?", (utc_text(now), event["event_id"]))


def closure(db, event):
    row = db.execute("SELECT evidence FROM cpu_replacements WHERE event_id=?", (event["event_id"],)).fetchone()
    proof = json.loads(row[0]) if row else None
    summary = f"Pod 교체로 종료 · {proof['old_pod_uid']} → {proof['replacement_pod_uid']}" if proof else None
    return {
        "closure_summary": summary,
        "closure_reason": "pod_replaced" if proof else ("cpu_recovered" if event["recovered_at"] else None),
        "replacement_pod_uid": proof["replacement_pod_uid"] if proof else None,
        "closure_evidence": proof,
    }

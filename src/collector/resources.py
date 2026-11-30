"""Node Heartbeats and complete per-node resource snapshots for the shared SQLite DB."""

import asyncio
import hashlib
import logging
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.collector import cpu, cpu_inventory, nodes, paths, product, services
from src.collector import topology
from src.collector.common import RETENTION, Count, Identifier, NativeTimestamp, UtcTimestamp, utc_text
from src.detection.heartbeat import TIMEOUT, expire_nodes, observe_heartbeat

RESOURCE_DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard" / "resources.html"
NETWORK_FIELDS = ("network_interval_start", "network_interval_end", "network_rate_status")
NETWORK_REUSE = timedelta(seconds=20)
Nonnegative = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


class Heartbeat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: Identifier
    boot_id: Identifier
    seq: Count
    node_id: Identifier
    observed_at: UtcTimestamp


class Resource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["node", "pod"]
    namespace: Identifier | None
    service_id: Identifier | None
    pod_uid: Identifier | None
    pod_name: Identifier | None
    cpu_cores: Nonnegative | None
    memory_bytes: Count | None
    rx_bytes: Count | None
    tx_bytes: Count | None
    rx_bytes_per_second: Nonnegative | None
    tx_bytes_per_second: Nonnegative | None

    network_interval_start: NativeTimestamp | None = None
    network_interval_end: NativeTimestamp | None = None
    network_rate_status: Literal["measured", "reused", "unavailable"] | None = None

    @model_validator(mode="after")
    def check_network(self):
        start, end = self.network_interval_start, self.network_interval_end
        if self.network_rate_status in ("measured", "reused"):
            if not start or not end or start[:-1] >= end[:-1]:
                raise ValueError("measured and reused rates require an increasing measurement interval")
            if self.rx_bytes_per_second is None and self.tx_bytes_per_second is None:
                raise ValueError("a measured or reused interval needs at least one rate")
        elif start is not None or end is not None:
            raise ValueError("measurement interval requires measured or reused status")
        elif self.network_rate_status == "unavailable" and (
            self.rx_bytes_per_second is not None or self.tx_bytes_per_second is not None
        ):
            raise ValueError("unavailable rates must be null")
        return self

    @model_validator(mode="after")
    def check_identity(self):
        if self.scope == "node" and any((self.namespace, self.service_id, self.pod_uid, self.pod_name)):
            raise ValueError("node rows require null Pod identity fields")
        if self.scope == "pod" and not (self.namespace and self.pod_uid):
            raise ValueError("Pod rows require a namespace and UID")
        return self


class Snapshot(Heartbeat):
    resources: list[Resource]
    container_cpu: list[cpu.ContainerCPU] = Field(default_factory=list)

    pod_inventory: cpu_inventory.Inventory | None = None

    @model_validator(mode="after")
    def unique_targets(self):
        cutoff = utc_text(self.observed_at - NETWORK_REUSE)[:-1]
        observed = utc_text(self.observed_at)[:-1]
        for row in self.resources:
            if row.network_rate_status == "reused" and not cutoff <= row.network_interval_end[:-1] <= observed:
                raise ValueError("reused network interval must end within 20 seconds before observation")
        keys = {(r.namespace, r.pod_uid) for r in self.resources}
        if len(keys) != len(self.resources):
            raise ValueError("duplicate target in snapshot")
        targets = {(r.namespace, r.pod_uid, r.container_name) for r in self.container_cpu}
        if len(targets) != len(self.container_cpu):
            raise ValueError("duplicate container in snapshot")
        return self


SCHEMA = """
CREATE TABLE IF NOT EXISTS resource_messages (
    id INTEGER PRIMARY KEY, agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
    kind TEXT NOT NULL, node_id TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL,
    digest BLOB NOT NULL, UNIQUE(agent_id, boot_id, seq)
);
CREATE INDEX IF NOT EXISTS resource_time ON resource_messages(observed_at);
CREATE INDEX IF NOT EXISTS resource_node_time ON resource_messages(node_id, observed_at);
CREATE TABLE IF NOT EXISTS resource_rows (
    message_id INTEGER NOT NULL REFERENCES resource_messages(id) ON DELETE CASCADE,
    scope TEXT NOT NULL, namespace TEXT, service_id TEXT, pod_uid TEXT, pod_name TEXT,
    cpu_cores REAL, memory_bytes INTEGER, rx_bytes INTEGER, tx_bytes INTEGER,
    rx_bytes_per_second REAL, tx_bytes_per_second REAL
);
CREATE INDEX IF NOT EXISTS resource_message_rows ON resource_rows(message_id);
CREATE INDEX IF NOT EXISTS resource_service ON resource_rows(service_id, message_id);
CREATE INDEX IF NOT EXISTS resource_pod ON resource_rows(pod_uid, message_id);
CREATE TABLE IF NOT EXISTS resource_nodes (
    node_id TEXT PRIMARY KEY, agent_id TEXT, boot_id TEXT, newest_observed TEXT,
    hb_seq INTEGER, hb_observed TEXT, last_heartbeat_at TEXT, status TEXT DEFAULT 'UNKNOWN',
    recovery_count INTEGER NOT NULL DEFAULT 0, snap_seq INTEGER, snap_observed TEXT,
    latest_snapshot INTEGER REFERENCES resource_messages(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS latest_snapshot_id ON resource_nodes(latest_snapshot);
CREATE TABLE IF NOT EXISTS resource_boots (
    node_id TEXT NOT NULL, agent_id TEXT NOT NULL, boot_id TEXT NOT NULL,
    PRIMARY KEY(node_id,agent_id,boot_id)
);
CREATE TABLE IF NOT EXISTS heartbeat_events (
    event_id TEXT PRIMARY KEY, node_id TEXT NOT NULL, rule_version TEXT NOT NULL DEFAULT 'heartbeat-v1',
    severity TEXT NOT NULL DEFAULT 'WARNING', opened_at TEXT NOT NULL,
    last_heartbeat_at TEXT NOT NULL, recovered_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS heartbeat_open ON heartbeat_events(node_id) WHERE recovered_at IS NULL;
"""

COLUMNS = tuple(Resource.model_fields)
SELECT_COLUMNS = ", ".join("r." + name for name in COLUMNS)
INSERT_ROW = ("INSERT INTO resource_rows(message_id," + ",".join(COLUMNS) + ") VALUES (" +
              ",".join("?" for _ in range(len(COLUMNS) + 1)) + ")")


def maintain(connect, clock):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        now = clock()
        expire_nodes(db, now)
        cutoff = utc_text(now - RETENTION)
        db.execute("DELETE FROM product_samples WHERE observed_at < ?", (cutoff,))
        db.execute("DELETE FROM topology_observations WHERE observed_at < ?", (cutoff,))
        paths.prune(db, cutoff)
        services.prune(db, cutoff)
        db.execute("DELETE FROM resource_messages WHERE observed_at < ?", (cutoff,))
        db.execute("DELETE FROM cpu_events WHERE recovered_at < ?", (cutoff,))
        db.execute("DELETE FROM cpu_tracks WHERE poll_at < ?", (cutoff,))
        db.execute("DELETE FROM heartbeat_events WHERE recovered_at < ?", (cutoff,))


@asynccontextmanager
async def resource_lifespan(connect, clock):
    with closing(connect()) as db:
        db.executescript(SCHEMA + cpu.SCHEMA + cpu_inventory.SCHEMA + paths.SCHEMA + nodes.SCHEMA + topology.SCHEMA + product.SCHEMA)
        # Install the extension atomically for both new and pre-extension databases.
        db.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in db.execute("PRAGMA table_info(resource_rows)")}
        for field in NETWORK_FIELDS:
            if field not in columns:
                db.execute(f"ALTER TABLE resource_rows ADD COLUMN {field} TEXT")
        db.commit()
    maintain(connect, clock)
    stop = asyncio.Event()

    async def tick():
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await asyncio.to_thread(maintain, connect, clock)
            except sqlite3.OperationalError:
                logging.exception("resource maintenance failed; retrying on next tick")

    task = asyncio.create_task(tick())
    try:
        yield
    finally:
        stop.set()
        await task


def advance_node(db, message, kind, message_id, now):
    db.execute("INSERT OR IGNORE INTO resource_nodes(node_id) VALUES (?)", (message.node_id,))
    if now - message.observed_at >= TIMEOUT:
        return False
    node = db.execute("SELECT * FROM resource_nodes WHERE node_id=?", (message.node_id,)).fetchone()
    observed = utc_text(message.observed_at)
    member = (message.node_id, message.agent_id, message.boot_id)
    if (node["agent_id"], node["boot_id"]) != member[1:]:
        seen = db.execute("SELECT 1 FROM resource_boots WHERE node_id=? AND agent_id=? AND boot_id=?",
                          member).fetchone()
        if seen or (node["newest_observed"] and observed <= node["newest_observed"]):
            return False
        db.execute("INSERT INTO resource_boots VALUES (?,?,?)", member)
        db.execute("""UPDATE resource_nodes SET agent_id=?,boot_id=?,hb_seq=NULL,snap_seq=NULL,
                         recovery_count=0 WHERE node_id=?""", (*member[1:], message.node_id))
        node = db.execute("SELECT * FROM resource_nodes WHERE node_id=?", (message.node_id,)).fetchone()

    # Heartbeats and snapshots are independent streams and may arrive out of order.
    stream = "hb" if kind == "heartbeat" else "snap"
    seq, previous = node[stream + "_seq"], node[stream + "_observed"]
    if (seq is not None and message.seq <= seq) or (previous and observed <= previous):
        return False
    if kind == "heartbeat":
        observe_heartbeat(db, node, message, message_id, utc_text(now))
    else:
        db.execute("UPDATE resource_nodes SET latest_snapshot=?,snap_seq=?,snap_observed=? WHERE node_id=?",
                   (message_id, message.seq, observed, message.node_id))
    db.execute("""UPDATE resource_nodes SET newest_observed=? WHERE node_id=?
                  AND (newest_observed IS NULL OR newest_observed < ?)""", (observed, message.node_id, observed))
    return True


def resource_router(connect, clock):
    router = APIRouter()
    router.include_router(cpu.cpu_router(connect, clock, RETENTION))
    router.include_router(nodes.node_router(connect, clock, RETENTION))

    def ingest(message, kind):
        key = (message.agent_id, message.boot_id, message.seq)
        # Legacy rows have no network metadata in their original digest.
        exclude = {}
        if kind == "snapshot":
            if not message.container_cpu:
                exclude["container_cpu"] = True
            if message.pod_inventory is None:
                exclude["pod_inventory"] = True
            exclude["resources"] = {i: set(NETWORK_FIELDS) for i, row in enumerate(message.resources)
                                    if row.network_rate_status is None}
        digest = hashlib.sha256(message.model_dump_json(exclude=exclude).encode()).digest()
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = clock()
            prior = db.execute("""SELECT kind,digest FROM resource_messages
                                  WHERE agent_id=? AND boot_id=? AND seq=?""", key).fetchone()
            if prior:
                if tuple(prior) != (kind, digest):
                    raise HTTPException(409, "different content for existing message key")
                return {"result": "duplicate"}
            if message.observed_at > now + timedelta(seconds=5):
                raise HTTPException(422, "observed_at exceeds allowed clock skew")
            if message.observed_at < now - RETENTION:
                return {"result": "expired"}
            observed = utc_text(message.observed_at)
            stored = db.execute("""INSERT INTO resource_messages
                (agent_id,boot_id,seq,kind,node_id,observed_at,received_at,digest)
                VALUES (?,?,?,?,?,?,?,?)""",
                (*key, kind, message.node_id, observed, utc_text(now), digest))
            if kind == "snapshot":
                db.executemany(INSERT_ROW, ((stored.lastrowid, *r.model_dump().values()) for r in message.resources))
            expire_nodes(db, now)
            previous = None
            if kind == "snapshot" and message.container_cpu:
                previous = db.execute("SELECT latest_snapshot FROM resource_nodes WHERE node_id=?",
                                      (message.node_id,)).fetchone()
            advanced = advance_node(db, message, kind, stored.lastrowid, now)
            if kind == "heartbeat" and not advanced:
                db.execute("INSERT INTO heartbeat_observations(message_id,accepted) VALUES (?,0)", (stored.lastrowid,))
            if kind == "snapshot" and message.container_cpu:
                cpu.save_cpu(db, message, stored.lastrowid, previous[0] if previous else None, advanced, now)
            if kind == "snapshot" and advanced and message.pod_inventory:
                cpu_inventory.reconcile(db, message, stored.lastrowid, now)
        return {"result": "evaluated" if advanced else "stored"}

    @router.post("/api/v1/heartbeats")
    def heartbeat(message: Heartbeat):
        return ingest(message, "heartbeat")

    @router.post("/api/v1/resource-snapshots")
    def snapshot(message: Snapshot):
        return ingest(message, "snapshot")

    @router.get("/api/v1/resources/latest")
    def latest():
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = clock()
            expire_nodes(db, now)
            nodes = db.execute("""SELECT node_id,last_heartbeat_at,status
                                  FROM resource_nodes ORDER BY node_id""").fetchall()
            rows = db.execute(f"""SELECT m.node_id,m.observed_at,{SELECT_COLUMNS} FROM resource_nodes n
                JOIN resource_messages m ON m.id=n.latest_snapshot JOIN resource_rows r ON r.message_id=m.id
                WHERE m.observed_at>=? ORDER BY m.node_id,r.scope,r.namespace,r.pod_uid""",
                (utc_text(now - RETENTION),)).fetchall()
        return {"nodes": [dict(n) for n in nodes], "resources": [dict(r) for r in rows]}

    @router.get("/api/v1/resources/history")
    def history(node_id: str | None = None, service_id: str | None = None, pod_uid: str | None = None,
                start: UtcTimestamp | None = None, end: UtcTimestamp | None = None):
        if start and end and start > end:
            raise HTTPException(422, "start must not follow end")
        cutoff = clock() - RETENTION
        conditions, params = ["m.observed_at>=?"], [utc_text(max(start, cutoff) if start else cutoff)]
        for field, value in (("m.node_id", node_id), ("r.service_id", service_id), ("r.pod_uid", pod_uid)):
            if value is not None:
                conditions.append(field + "=?")
                params.append(value)
        if end:
            conditions.append("m.observed_at<?")
            params.append(utc_text(end))
        with closing(connect()) as db:
            rows = db.execute(f"""SELECT m.node_id,m.observed_at,{SELECT_COLUMNS} FROM resource_messages m
                JOIN resource_rows r ON r.message_id=m.id WHERE {' AND '.join(conditions)}
                ORDER BY m.observed_at,m.id,r.rowid""", params).fetchall()
        return {"resources": [dict(r) for r in rows]}

    @router.get("/resources", include_in_schema=False)
    def dashboard():
        if not RESOURCE_DASHBOARD.is_file():
            raise HTTPException(404, "resource dashboard file is unavailable")
        return FileResponse(RESOURCE_DASHBOARD, media_type="text/html", headers={"Cache-Control": "no-cache"})

    return router

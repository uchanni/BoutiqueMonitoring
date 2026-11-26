"""Five-minute service map from data-bearing sockets observed in destination Pods."""
from contextlib import closing
from datetime import timedelta
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.agent.service_catalog import SERVICES
from src.collector.common import RETENTION, UtcTimestamp, utc_text

WINDOW = timedelta(minutes=5)
SOURCE = "pod_tcp_sockets"
# The observer sees the listening container port, after Kubernetes Service translation.
LISTEN_PORTS = {service: port for service, (_, port) in SERVICES.items()}
LISTEN_PORTS.update(frontend=8080, emailservice=8080)
SCHEMA = """
CREATE TABLE IF NOT EXISTS topology_observations (
    destination TEXT NOT NULL, destination_pod_uid TEXT NOT NULL,
    observed_at TEXT NOT NULL, received_at TEXT NOT NULL,
    source TEXT NOT NULL, source_pod_uid TEXT NOT NULL,
    source_ip TEXT NOT NULL, source_port INTEGER NOT NULL,
    destination_ip TEXT NOT NULL, destination_port INTEGER NOT NULL,
    bytes_received INTEGER NOT NULL, bytes_sent INTEGER NOT NULL,
    PRIMARY KEY (destination_pod_uid, observed_at, source_ip, source_port, destination_ip, destination_port)
);
CREATE INDEX IF NOT EXISTS topology_time ON topology_observations(observed_at);
"""

Port = Annotated[int, Field(strict=True, ge=1, le=65535)]
ByteCount = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
PodUID = Annotated[str, Field(min_length=1, max_length=128)]
Address = IPv4Address | IPv6Address


class Peer(BaseModel):
    source: str
    source_pod_uid: PodUID
    source_ip: Address
    source_port: Port
    destination_ip: Address
    destination_port: Port
    bytes_received: ByteCount
    bytes_sent: ByteCount


class Observation(BaseModel):
    destination: str
    destination_pod_uid: PodUID
    observed_at: UtcTimestamp
    peers: list[Peer] = Field(max_length=1024)


def topology_router(connect, clock):
    router = APIRouter(prefix="/api/v1/topology")

    @router.post("/observations")
    def ingest(batch: Observation):
        now = clock()
        dest = batch.destination
        if dest not in SERVICES or any(p.source not in SERVICES or
                p.destination_port != LISTEN_PORTS[dest] or p.source_pod_uid == batch.destination_pod_uid
                for p in batch.peers):
            raise HTTPException(422, "Expected app Pod peers and the destination container port")
        if batch.observed_at > now + timedelta(seconds=5):
            raise HTTPException(422, "Observation is in the future")
        if batch.observed_at < now - RETENTION:
            return {"result": "expired", "inserted": 0}
        with closing(connect()) as db, db:
            rows = [(dest, batch.destination_pod_uid, utc_text(batch.observed_at), utc_text(now),
                     p.source, p.source_pod_uid, str(p.source_ip), p.source_port, str(p.destination_ip),
                     p.destination_port, p.bytes_received, p.bytes_sent) for p in batch.peers]
            db.executemany("""INSERT INTO topology_observations
                (destination,destination_pod_uid,observed_at,received_at,source,source_pod_uid,
                 source_ip,source_port,destination_ip,destination_port,bytes_received,bytes_sent)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""", rows)
            return {"result": "accepted", "inserted": db.total_changes}

    def bounds(end):
        now = clock()
        end = end or now
        if not now - RETENTION <= end <= now:
            raise HTTPException(422, "Window end is outside retention")
        return utc_text(end - WINDOW), utc_text(end), utc_text(end)

    # A saved window end reproduces what was known then, including for late uploads.
    where = " WHERE observed_at > ? AND observed_at <= ? AND received_at <= ?"

    @router.get("")
    def graph(end: UtcTimestamp | None = None):
        params = bounds(end)
        with closing(connect()) as db:
            rows = db.execute("""SELECT source,destination,COUNT(*) AS observations,
                MAX(observed_at) AS last_observed_at FROM topology_observations""" + where +
                " GROUP BY source,destination ORDER BY source,destination", params).fetchall()
        return {"generated_at": params[1], "window_seconds": int(WINDOW.total_seconds()),
                "observation_source": SOURCE, "nodes": [{"service_id": s} for s in SERVICES],
                "edges": [dict(row) for row in rows]}

    @router.get("/observations")
    def observations(end: UtcTimestamp | None = None):
        params = bounds(end)
        with closing(connect()) as db:
            rows = db.execute("SELECT * FROM topology_observations" + where +
                              " ORDER BY observed_at,destination,source,source_port", params).fetchall()
        return {"generated_at": params[1], "observation_source": SOURCE,
                "observations": [dict(row) for row in rows]}

    return router

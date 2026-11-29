"""Five-minute service map from data-bearing sockets observed in destination Pods."""
from contextlib import closing
from datetime import timedelta
from ipaddress import IPv4Address, IPv6Address
from typing import Annotated

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from src.agent.service_catalog import SERVICES
from src.collector.common import RETENTION, UtcTimestamp, utc_text
from src.collector.paths import PATH_FIELDS, SAMPLE_FIELDS, path_status, probe_stats
from src.detection.path import FRESHNESS
from src.detection.payment import PAYMENT, STALE_SECONDS, classify

WINDOW = timedelta(minutes=5)
SOURCE = "pod_tcp_sockets"
CHECKOUT = "checkoutservice"
PROBE_PATH = (CHECKOUT, PAYMENT, 50051, "tcp_connect")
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
CREATE INDEX IF NOT EXISTS topology_relation_time ON topology_observations(source,destination,observed_at);
"""

Port = Annotated[int, Field(strict=True, ge=1, le=65535)]
ByteCount = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
PodUID = Annotated[str, Field(min_length=1, max_length=128)]
Address = IPv4Address | IPv6Address


# Running/namespace/hostNetwork and IP ownership come from the observer's Pod
# snapshot; the collector validates the identities available on the existing wire.
AppLabel = Annotated[str, Field(min_length=1, max_length=63, pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")]
EXCLUDED_SOURCES = {"redis-cart", "loadgenerator"}


class Peer(BaseModel):
    source: AppLabel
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


def checkout_samples(db, window):
    """Return the measured source/target only. The independent control probe is a different route."""
    return db.execute(
        f"""SELECT {PATH_FIELDS},{SAMPLE_FIELDS},s.path_id FROM tcp_paths p JOIN path_samples s USING(path_id)
            WHERE p.source_id=? AND p.destination_id=? AND p.port=? AND p.method=?
              AND s.observed_at>? AND s.observed_at<=? AND s.received_at<=?
            ORDER BY s.observed_at,s.sample_id""", (*PROBE_PATH, *window)
    ).fetchall()


def checkout_quality(db, window, end):
    samples = checkout_samples(db, window)
    if not samples:
        return None
    latest = next((row for row in reversed(samples) if row["voted"]), samples[-1])
    active = dict(db.execute(
        """SELECT rule_version,event_id FROM path_events WHERE path_id=? AND opened_at<=?
           AND (recovered_at IS NULL OR recovered_at>?)""", (latest["path_id"], *window[1:])
    ))
    recovery = db.execute(
        """SELECT event_id,recovered_at FROM path_events WHERE path_id=? AND recovered_at>? AND recovered_at<=?
           ORDER BY recovered_at DESC,rowid DESC LIMIT 1""", (latest["path_id"], *window[:2])
    ).fetchone()
    return {
        "source": "active_tcp_probe", "source_id": latest["source_id"], "destination_id": latest["destination_id"],
        "port": latest["port"], "method": latest["method"],
        "status": path_status(latest, utc_text(end - FRESHNESS), active),
        "last_observed_at": latest["observed_at"], "latest_sample_id": latest["sample_id"],
        "open_event_ids": active, "recent_recovery": dict(recovery) if recovery else None,
        "sample_ids": [s["sample_id"] for s in samples], **probe_stats(samples)
    }


def latest_payment_vote(db, source, end):
    return db.execute(
        """SELECT ? AS service_id,* FROM samples WHERE source_id=? AND voted=1
           AND observed_at<=? AND received_at<=? ORDER BY slot DESC LIMIT 1""", (PAYMENT, source, end, end)
    ).fetchone()


def payment_availability(db, source, end):
    stamp = utc_text(end)
    sample = latest_payment_vote(db, source, stamp)
    event = db.execute(
        """SELECT event_id FROM events WHERE opened_at<=? AND (recovered_at IS NULL OR recovered_at>?)""",
        (stamp, stamp)
    ).fetchone()
    status = "UNKNOWN"
    if sample and sample["observed_at"] > utc_text(end - timedelta(seconds=STALE_SECONDS)):
        signal = classify(sample["ready_endpoints"], sample["probe_result"])
        if signal != "unknown" and event:
            status = "DOWN"
        elif signal == "good":
            status = "UP"
    return {
        "service_id": PAYMENT, "source_id": source, "status": status, "sample_id": sample["id"] if sample else None,
        "ready_endpoints": sample["ready_endpoints"] if sample else None,
        "probe_result": sample["probe_result"] if sample else None, "observed_at": sample["observed_at"] if sample else None,
        "event_id": event["event_id"] if event else None
    }


def topology_router(connect, clock, payment_source):
    router = APIRouter(prefix="/api/v1/topology")

    @router.post("/observations")
    def ingest(batch: Observation):
        now = clock()
        dest = batch.destination
        if dest not in SERVICES or any(p.source in EXCLUDED_SOURCES or
                p.destination_port != LISTEN_PORTS[dest] or p.source_pod_uid == batch.destination_pod_uid
                for p in batch.peers):
            raise HTTPException(422, "Expected app Pod peers and the destination container port")
        owners = {}
        for peer in batch.peers:
            for ip, owner in ((peer.source_ip, (peer.source, peer.source_pod_uid)),
                              (peer.destination_ip, (dest, batch.destination_pod_uid))):
                if owners.setdefault(ip, owner) != owner:
                    raise HTTPException(422, "Multiple Pod identities for one observed address")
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
        return end, (utc_text(end - WINDOW), utc_text(end), utc_text(end))

    # A saved window end reproduces what was known then, including for late uploads.
    where = " WHERE observed_at > ? AND observed_at <= ? AND received_at <= ?"

    @router.get("")
    def graph(end: UtcTimestamp | None = None):
        with closing(connect()) as db:
            db.execute("BEGIN")
            end, window = bounds(end)
            edges = [dict(row) for row in db.execute(
                """SELECT source,destination,COUNT(*) AS observations,MAX(observed_at) AS last_observed_at
                   FROM topology_observations""" + where + " GROUP BY source,destination ORDER BY source,destination",
                window
            )]
            quality = checkout_quality(db, window, end)
            checkout_edge = next((edge for edge in edges if (edge["source"], edge["destination"]) == PROBE_PATH[:2]), None)
            # Keep an already observed route visible through a sustained fault. A probe alone cannot create an edge.
            retain_known_route = quality and (quality["status"] in ("WARN", "FAILED") or
                                              (quality["status"] == "NORMAL" and quality["recent_recovery"]))
            if checkout_edge is None and retain_known_route:
                witness = db.execute(
                    """SELECT observed_at FROM topology_observations WHERE source=? AND destination=?
                        AND observed_at>=? AND observed_at<=? AND received_at<=? ORDER BY observed_at DESC LIMIT 1""",
                    (CHECKOUT, PAYMENT, utc_text(end - RETENTION), *window[1:])
                ).fetchone()
                if witness:
                    checkout_edge = dict(source=CHECKOUT, destination=PAYMENT, observations=0,
                                         last_observed_at=witness["observed_at"])
                    edges.append(checkout_edge)
                    edges.sort(key=lambda e: (e["source"], e["destination"]))
            for edge in edges:
                edge["quality"] = quality if edge is checkout_edge else None
                if edge["observations"]:
                    edge["visibility_reason"] = "observed"
                else:
                    edge["visibility_reason"] = "recent_recovery" if quality["status"] == "NORMAL" else "active_incident"
            payment = payment_availability(db, payment_source, end)
        dynamic = sorted({edge["source"] for edge in edges if edge["observations"]} - SERVICES.keys())
        return {"generated_at": window[1], "window_seconds": int(WINDOW.total_seconds()),
                "observation_source": SOURCE, "nodes": [{"service_id": s} for s in (*SERVICES, *dynamic)],
                "edges": edges, "payment_availability": payment}

    @router.get("/observations")
    def observations(end: UtcTimestamp | None = None):
        with closing(connect()) as db:
            db.execute("BEGIN")
            _, window = bounds(end)
            rows = db.execute("SELECT * FROM topology_observations" + where +
                              " ORDER BY observed_at,destination,source,source_port", window).fetchall()
            path_rows = checkout_samples(db, window)
            payment = latest_payment_vote(db, payment_source, window[1])
        return {"generated_at": window[1], "observation_source": SOURCE,
                "observations": [dict(row) for row in rows], "path_samples": [dict(row) for row in path_rows],
                "payment_sample": dict(payment) if payment else None}

    return router

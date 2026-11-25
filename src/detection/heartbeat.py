"""Persistent node liveness. All transitions run in the caller's write transaction."""

import json
from datetime import timedelta
from uuid import uuid4

from src.collector.common import utc_text

TIMEOUT = timedelta(seconds=20)


def freeze_opening(db, node, opened_at):
    event_id = str(uuid4())
    db.execute(
        """INSERT INTO heartbeat_events(event_id,node_id,opened_at,last_heartbeat_at)
           VALUES (?,?,?,?)""",
        (event_id, node["node_id"], opened_at, node["last_heartbeat_at"]),
    )
    placement = db.execute(
        """SELECT id AS message_id, node_id,agent_id,boot_id,seq,observed_at,received_at
           FROM resource_messages WHERE id=? AND node_id=? AND kind='snapshot'""",
        (node["latest_snapshot"], node["node_id"]),
    ).fetchone()
    affected = None
    if placement:
        affected = [
            dict(r)
            for r in db.execute(
                """SELECT service_id,pod_uid,pod_name,namespace FROM resource_rows
               WHERE message_id=? AND scope='pod' ORDER BY namespace,service_id,pod_uid""",
                (placement["message_id"],),
            )
        ]
    db.execute(
        """INSERT INTO heartbeat_event_evidence(event_id,placement,affected,opening_heartbeat)
           VALUES (?,?,?,(SELECT sample FROM node_last_heartbeat WHERE node_id=?))""",
        (
            event_id,
            json.dumps(dict(placement)) if placement else None,
            json.dumps(affected) if affected is not None else None,
            node["node_id"],
        ),
    )


def expire_nodes(db, now):
    expired = db.execute(
        """SELECT node_id, status, last_heartbeat_at, latest_snapshot FROM resource_nodes
           WHERE last_heartbeat_at <= ? AND (status='HEALTHY' OR recovery_count=1)""",
        (utc_text(now - TIMEOUT),),
    ).fetchall()
    for node in expired:
        if node["status"] == "HEALTHY":
            freeze_opening(db, node, utc_text(now))
        db.execute(
            "UPDATE resource_nodes SET status='SUSPECTED', recovery_count=0 WHERE node_id=?", (node["node_id"],)
        )


def observe_heartbeat(db, node, message, message_id, received):
    sample_id = db.execute(
        "INSERT INTO heartbeat_observations(message_id,accepted) VALUES (?,1)", (message_id,)
    ).lastrowid
    sample = {
        "sample_id": sample_id,
        "agent_id": message.agent_id,
        "boot_id": message.boot_id,
        "seq": message.seq,
        "node_id": message.node_id,
        "observed_at": utc_text(message.observed_at),
        "received_at": received,
        "accepted": True,
    }
    recovering = node["status"] == "SUSPECTED"
    # advance_node resets recovery_count on boot changes; expire_nodes resets it after another timeout.
    second = recovering and node["recovery_count"] == 1
    if second:
        event = db.execute(
            "SELECT event_id FROM heartbeat_events WHERE node_id=? AND recovered_at IS NULL", (message.node_id,)
        ).fetchone()
        prior = db.execute("SELECT sample FROM node_last_heartbeat WHERE node_id=?", (message.node_id,)).fetchone()
        # A partially recovered legacy event can lack the first receipt. Preserve only verifiable evidence.
        recovery = ([json.loads(prior["sample"])] if prior else []) + [sample]
        db.execute("UPDATE heartbeat_events SET recovered_at=? WHERE event_id=?", (received, event["event_id"]))
        db.execute(
            """INSERT INTO heartbeat_event_evidence(event_id,recovery_heartbeats) VALUES (?,?)
                      ON CONFLICT(event_id) DO UPDATE SET recovery_heartbeats=excluded.recovery_heartbeats""",
            (event["event_id"], json.dumps(recovery)),
        )
    db.execute(
        """INSERT INTO node_last_heartbeat(node_id,sample) VALUES (?,?)
                  ON CONFLICT(node_id) DO UPDATE SET sample=excluded.sample""",
        (message.node_id, json.dumps(sample)),
    )
    waiting = recovering and not second
    db.execute(
        """UPDATE resource_nodes SET hb_seq=?, hb_observed=?, last_heartbeat_at=?,
                   status=?, recovery_count=? WHERE node_id=?""",
        (
            message.seq,
            sample["observed_at"],
            received,
            "SUSPECTED" if waiting else "HEALTHY",
            int(waiting),
            message.node_id,
        ),
    )

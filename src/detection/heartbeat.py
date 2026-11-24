"""Persistent node liveness. All transitions run in the caller's write transaction."""

from datetime import timedelta
from uuid import uuid4

from src.collector.common import utc_text

TIMEOUT = timedelta(seconds=20)


def expire_nodes(db, now):
    expired = db.execute(
        """SELECT node_id, status, last_heartbeat_at FROM resource_nodes
           WHERE last_heartbeat_at <= ? AND (status='HEALTHY' OR recovery_count=1)""",
        (utc_text(now - TIMEOUT),),
    ).fetchall()
    for row in expired:
        if row["status"] == "HEALTHY":
            db.execute(
                """INSERT INTO heartbeat_events(event_id,node_id,opened_at,last_heartbeat_at)
                   VALUES (?,?,?,?)""",
                (str(uuid4()), row["node_id"], utc_text(now), row["last_heartbeat_at"]),
            )
        db.execute("UPDATE resource_nodes SET status='SUSPECTED', recovery_count=0 WHERE node_id=?",
                   (row["node_id"],))


def observe_heartbeat(db, node, message, received):
    recovering = node["status"] == "SUSPECTED"
    same_boot = (node["agent_id"], node["boot_id"]) == (message.agent_id, message.boot_id)
    second = recovering and same_boot and node["recovery_count"] == 1
    if second:
        db.execute(
            "UPDATE heartbeat_events SET recovered_at=? WHERE node_id=? AND recovered_at IS NULL",
            (received, message.node_id),
        )
    waiting = recovering and not second
    db.execute(
        """UPDATE resource_nodes SET hb_seq=?, hb_observed=?, last_heartbeat_at=?,
                   status=?, recovery_count=? WHERE node_id=?""",
        (message.seq, utc_text(message.observed_at), received,
         "SUSPECTED" if waiting else "HEALTHY", int(waiting), message.node_id),
    )

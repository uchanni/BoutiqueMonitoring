"""Export a completed measurement window from the running Collector's SQLite file.

Run inside the Collector as "python -B - START END" with this file on stdin.
STDOUT contains compact JSON. All time fields use UTC.
"""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Provide timestamps with a UTC offset")
    return parsed.astimezone(timezone.utc)


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def availability(db, source, start, end):
    sql = """SELECT service_id, id AS sample_id, agent_id, boot_id, seq, source_id,
                    slot, observed_at, received_at, ready_endpoints, probe_result, latency_ms, voted
             FROM availability_samples WHERE source_id=? AND service_id=?"""
    services = db.execute("SELECT DISTINCT service_id FROM service_samples UNION SELECT 'paymentservice'")
    output = []
    for (service_id,) in services:
        identity = (source, service_id)
        rows = db.execute(sql + " AND observed_at>=? AND observed_at<?", (*identity, start, end))
        output.extend(dict(row) for row in rows)
        # Keep an eligible witness on each side, even for a wholly missing stream in the window.
        for condition, bound, order in (("<", start, "DESC"), (">=", end, "ASC")):
            row = db.execute(sql + f" AND voted=1 AND observed_at{condition}?"
                             + f" ORDER BY observed_at {order}, id {order} LIMIT 1",
                             (*identity, bound)).fetchone()
            if row is not None:
                output.append(dict(row))
    return sorted(output, key=lambda r: (r["service_id"], r["observed_at"], r["sample_id"]))


def heartbeats(db, start, end):
    select = """SELECT h.sample_id,h.accepted,m.node_id,m.agent_id,m.boot_id,m.seq,m.observed_at,m.received_at
                FROM heartbeat_observations h JOIN resource_messages m ON m.id=h.message_id
                WHERE m.kind='heartbeat'"""
    rows = db.execute(select + " AND m.received_at>=? AND m.received_at<?", (start, end))
    result = [dict(row) for row in rows]
    for (node,) in db.execute("SELECT node_id FROM resource_nodes"):
        for condition, bound, order in (("<", start, "DESC"), (">=", end, "ASC")):
            row = db.execute(select + f" AND m.node_id=? AND h.accepted=1 AND m.received_at{condition}?"
                             + f" ORDER BY m.received_at {order}, h.sample_id {order} LIMIT 1",
                             (node, bound)).fetchone()
            if row is not None:
                result.append(dict(row))
    return sorted(result, key=lambda r: (r["node_id"], r["received_at"], r["sample_id"]))


def resource_coverage(db, start, end):
    fields = ("cpu_cores", "memory_bytes", "rx_bytes", "tx_bytes", "rx_bytes_per_second", "tx_bytes_per_second")
    in_window = "m.kind='snapshot' AND m.observed_at>=? AND m.observed_at<?"
    snapshots = db.execute(f"""SELECT m.id AS message_id, m.node_id, m.observed_at, m.received_at
                               FROM resource_messages m WHERE {in_window} ORDER BY m.observed_at,m.id""",
                           (start, end))
    headers = [dict(row) for row in snapshots]
    identity = ("node_id", "scope", "namespace", "service_id", "pod_uid", "pod_name")
    streams = {}
    rows = db.execute(f"""SELECT m.node_id, r.scope, r.namespace, r.service_id, r.pod_uid, r.pod_name,
                                 m.id AS message_id, {", ".join("r." + f for f in fields)}
                          FROM resource_messages m JOIN resource_rows r ON r.message_id=m.id
                          WHERE {in_window} ORDER BY m.observed_at,m.id,r.scope,r.pod_uid""", (start, end))
    for row in rows:
        key = tuple(row[f] for f in identity)
        if key not in streams:
            streams[key] = dict(zip(identity, key), rows=[])
        streams[key]["rows"].append([row["message_id"], *(row[f] for f in fields)])
    return {"fields": fields, "snapshots": headers, "streams": list(streams.values())}


def incidents(db, start, end):
    tables = (
        ("events", "availability", "'paymentservice'"),
        ("service_events", "availability", "e.service_id"),
        ("cpu_events", "cpu", "e.service_id || ' ' || e.pod_uid || '/' || e.container_name"),
        ("heartbeat_events", "node", "e.node_id"),
        ("path_events", "path", "p.source_id || ' → ' || p.destination_id || ':' || p.port"),
    )
    result = []
    for table, kind, target in tables:
        join = " JOIN tcp_paths p USING (path_id)" if kind == "path" else ""
        rows = db.execute(
            f"""SELECT e.event_id, ? AS kind, ? AS origin, {target} AS target, e.rule_version,
                       e.severity,e.opened_at,e.recovered_at FROM {table} e {join}
                WHERE e.opened_at<? AND (e.recovered_at IS NULL OR e.recovered_at>=?)""",
            (kind, table, end, start),
        )
        # Include closures at start so the transition can be distinguished from an active incident.
        result.extend(dict(row) for row in rows)
    return sorted(result, key=lambda r: (r["opened_at"], r["event_id"]))


def export(path, source, start, end):
    if end <= start:
        raise ValueError("End must be later than start")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        # Pin one SQLite read snapshot before recording its UTC timestamp.
        db.execute("SELECT rootpage FROM sqlite_schema LIMIT 1").fetchone()
        exported = datetime.now(timezone.utc)
        if end > exported:
            raise ValueError("Measurement window is still open on the Collector clock")
        lo, hi = utc(start), utc(end)
        result = {
            "schema_version": 1, "start": lo, "end": hi, "exported_at": utc(exported),
            "followup_seconds": (exported - end).total_seconds(), "availability_source_id": source,
            "availability": availability(db, source, lo, hi), "heartbeats": heartbeats(db, lo, hi),
            "resources": resource_coverage(db, lo, hi), "incidents": incidents(db, lo, hi),
        }
        if db.execute("SELECT 1 FROM sqlite_schema WHERE name='product_samples'").fetchone():
            lower = utc(start - timedelta(minutes=5))
            rows = db.execute("""SELECT * FROM product_samples WHERE finished_at>=? AND finished_at<=?
                                 ORDER BY observed_at,sample_id""", (lower, hi))
            result["product_samples"] = [dict(row) for row in rows]
            anchor = db.execute("""SELECT * FROM product_samples WHERE finished_at<? AND received_at<=?
                                   ORDER BY observed_at DESC,sample_id DESC LIMIT 1""", (lower, lo)).fetchone()
            if anchor:
                result["product_samples"].insert(0, dict(anchor))
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=timestamp)
    parser.add_argument("end", type=timestamp)
    args = parser.parse_args()
    dump = export(Path(os.environ["E2_DB_PATH"]), os.environ.get("E2_SOURCE_ID", "payment-probe"),
                  args.start, args.end)
    json.dump(dump, sys.stdout, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    print()

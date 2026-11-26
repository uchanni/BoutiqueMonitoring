"""One-minute Pod resource and independent probe measurements for one service."""

from datetime import timedelta

from src.collector.common import utc_text
from src.collector.paths import WINDOW, probe_stats

BUCKET = timedelta(minutes=1)
MIB = 1024**2

# A node snapshot is a complete inventory. Count a measured absence as zero within
# a minute in which the service was actually seen on that node. An incomplete Pod
# measurement must not turn a partial sum into a total for all replicas.
RESOURCE_TOTALS = """
WITH observations AS (
    SELECT min(id) AS id, node_id FROM resource_messages
    WHERE kind='snapshot' AND observed_at>=? AND observed_at<?
    GROUP BY node_id, observed_at
), snapshot_totals AS (
    SELECT o.node_id, count(r.pod_uid) AS pods,
           CASE WHEN count(r.cpu_cores)=count(r.pod_uid) THEN total(r.cpu_cores) END AS cpu,
           CASE WHEN count(r.memory_bytes)=count(r.pod_uid) THEN total(r.memory_bytes) END AS memory
    FROM observations o LEFT JOIN resource_rows r
      ON r.message_id=o.id AND r.scope='pod' AND r.namespace='boutique' AND r.service_id=?
    GROUP BY o.id,o.node_id
), node_means AS (
    SELECT CASE WHEN count(CASE WHEN pods>0 THEN cpu END)>0 THEN avg(cpu) END AS cpu,
           CASE WHEN count(CASE WHEN pods>0 THEN memory END)>0 THEN avg(memory) END AS memory
    FROM snapshot_totals GROUP BY node_id HAVING max(pods)>0
)
SELECT CASE WHEN count(cpu)=count(*) THEN sum(cpu) END AS cpu_cores,
       CASE WHEN count(memory)=count(*) THEN sum(memory) END AS memory_bytes
FROM node_means
"""


def service_trends(db, service_id, source, now):
    start = now - WINDOW
    buckets = []
    for i in range(WINDOW // BUCKET):
        low = utc_text(start + i * BUCKET)
        high = utc_text(start + (i + 1) * BUCKET)
        resource = db.execute(RESOURCE_TOTALS, (low, high, service_id)).fetchone()
        probes = db.execute(
            """SELECT probe_result AS result,latency_ms FROM availability_samples
               WHERE service_id=? AND source_id=? AND observed_at>=? AND observed_at<?""",
            (service_id, source, low, high),
        )
        stats = probe_stats(probes)
        memory = resource["memory_bytes"]
        buckets.append(
            {
                "start": low,
                "end": high,
                "cpu_cores": resource["cpu_cores"],
                "memory_mib": memory / MIB if memory is not None else None,
                "p95_ms": stats["p95_ms"],
                "timeout_count": stats["timeout_count"] if stats["attempt_count"] else None,
                "attempt_count": stats["attempt_count"],
            }
        )
    return {
        "service_id": service_id,
        "window_start": utc_text(start),
        "window_end": utc_text(now),
        "bucket_seconds": int(BUCKET.total_seconds()),
        "buckets": buckets,
    }

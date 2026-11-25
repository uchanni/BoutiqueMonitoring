"""Paired Ready/probe availability rules. The caller owns the SQLite transaction."""

import sqlite3
from uuid import uuid4

SLOT_SECONDS = 5
STALE_SECONDS = 15
PAYMENT = "paymentservice"
RULE_VERSION = "payment-down-v1"


def classify(ready: int | None, probe: str) -> str:
    if ready == 0 and probe in ("error", "timeout"):
        return "bad"
    if ready is not None and ready >= 1 and probe == "success":
        return "good"
    return "unknown"


def apply_vote(
    db: sqlite3.Connection, sample_id: int, source: str, now: str, service_id: str = PAYMENT, method: str = "tcp"
) -> None:
    # Only the designated source's first admitted sample in each UTC slot votes.
    payment = service_id == PAYMENT
    event_table = "events" if payment else "service_events"
    sample_table = "samples" if payment else "service_samples"
    scope = "" if payment else " AND service_id=?"
    params = () if payment else (service_id,)
    votes = db.execute(
        f"""SELECT id, slot, agent_id, boot_id, ready_endpoints, probe_result FROM {sample_table}
           WHERE source_id = ? AND voted = 1{scope} ORDER BY slot DESC LIMIT 3""",
        (source, *params),
    ).fetchall()
    newest = votes[0]
    signal = classify(newest["ready_endpoints"], newest["probe_result"])
    event = db.execute(f"SELECT event_id FROM {event_table} WHERE recovered_at IS NULL{scope}", params).fetchone()
    if event and signal == "bad":
        db.execute(
            f"UPDATE {event_table} SET last_bad_sample = ? WHERE event_id = ?", (sample_id, event["event_id"])
        )
        return

    if (event and signal != "good") or (not event and signal != "bad"):
        return

    needed = 2 if event else 3
    streak = votes[:needed]
    if len(streak) != needed or any(
        row["slot"] != newest["slot"] - i
        or (not payment and (row["agent_id"], row["boot_id"]) != (newest["agent_id"], newest["boot_id"]))
        or classify(row["ready_endpoints"], row["probe_result"]) != signal
        for i, row in enumerate(streak)
    ):
        return

    if event:
        db.execute(
            f"""UPDATE {event_table} SET recovered_at = ?, recovery_sample = ?
                      WHERE event_id = ?""",
            (now, sample_id, event["event_id"]),
        )
    else:
        reason = f"{source}에서 5초 주기 3회 연속 Ready 0개 및 {method.upper()} 점검 실패"
        service_column = "" if payment else ",service_id"
        marker = "" if payment else ",?"
        db.execute(
            f"""INSERT INTO {event_table}(event_id, severity, rule_version, reason, opened_at,
                                  first_bad_sample, opening_sample, last_bad_sample{service_column})
               VALUES (?, 'CRITICAL', ?, ?, ?, ?, ?, ?{marker})""",
            (
                str(uuid4()),
                RULE_VERSION if payment else "service-down-v1",
                reason,
                now,
                streak[-1]["id"],
                sample_id,
                sample_id,
                *params,
            ),
        )

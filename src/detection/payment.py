"""E2 payment availability rule. The caller owns the SQLite transaction."""

import sqlite3
from uuid import uuid4


SLOT_SECONDS = 5
STALE_SECONDS = 15
RULE_VERSION = "payment-down-v1"


def classify(ready: int | None, probe: str) -> str:
    if ready == 0 and probe in ("error", "timeout"):
        return "bad"
    if ready is not None and ready >= 1 and probe == "success":
        return "good"
    return "unknown"


def apply_vote(db: sqlite3.Connection, sample_id: int, source: str, now: str) -> None:
    # Only the designated source's first admitted sample in each UTC slot votes.
    votes = db.execute(
        """SELECT id, slot, ready_endpoints, probe_result FROM samples
           WHERE source_id = ? AND voted = 1 ORDER BY slot DESC LIMIT 3""",
        (source,),
    ).fetchall()
    newest = votes[0]
    signal = classify(newest["ready_endpoints"], newest["probe_result"])
    event = db.execute("SELECT event_id FROM events WHERE recovered_at IS NULL").fetchone()
    if event and signal == "bad":
        db.execute("UPDATE events SET last_bad_sample = ? WHERE event_id = ?",
                   (sample_id, event["event_id"]))
        return

    if (event and signal != "good") or (not event and signal != "bad"):
        return

    needed = 2 if event else 3
    streak = votes[:needed]
    if len(streak) != needed or any(
        row["slot"] != newest["slot"] - i
        or classify(row["ready_endpoints"], row["probe_result"]) != signal
        for i, row in enumerate(streak)
    ):
        return

    if event:
        db.execute("""UPDATE events SET recovered_at = ?, recovery_sample = ?
                      WHERE event_id = ?""", (now, sample_id, event["event_id"]))
    else:
        reason = f"{source}에서 5초 주기 3회 연속 Ready 0개 및 TCP 점검 실패"
        db.execute(
            """INSERT INTO events(event_id, severity, rule_version, reason, opened_at,
                                  first_bad_sample, opening_sample, last_bad_sample)
               VALUES (?, 'CRITICAL', ?, ?, ?, ?, ?, ?)""",
            (str(uuid4()), RULE_VERSION, reason, now, streak[-1]["id"], sample_id, sample_id),
        )

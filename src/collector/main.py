"""Run from the repository root with uvicorn src.collector.main:app."""

import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from src.detection.payment import SLOT_SECONDS, STALE_SECONDS, apply_vote, classify


DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"
Identifier = Annotated[str, Field(min_length=1, pattern=r"\S")]
Count = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


class PaymentSample(BaseModel):
    agent_id: Identifier
    boot_id: Identifier
    seq: Count
    source_id: Identifier
    observed_at: datetime
    ready_endpoints: Count | None
    probe_result: Literal["success", "error", "timeout", "unknown"]
    latency_ms: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)] | None

    @field_validator("observed_at", mode="before")
    @classmethod
    def require_iso_timestamp(cls, value):
        if not isinstance(value, str) or "T" not in value:
            raise ValueError("observed_at must be an ISO 8601 UTC timestamp")
        return value

    @field_validator("observed_at")
    @classmethod
    def require_utc(cls, value: datetime):
        if value.utcoffset() != timedelta(0):
            raise ValueError("observed_at must have UTC offset zero")
        return value


SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY, agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
    source_id TEXT NOT NULL, observed_at TEXT NOT NULL, received_at TEXT NOT NULL,
    ready_endpoints INTEGER, probe_result TEXT NOT NULL, latency_ms REAL,
    slot INTEGER NOT NULL, voted INTEGER NOT NULL DEFAULT 0,
    UNIQUE(agent_id, boot_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_vote ON samples(source_id, slot) WHERE voted = 1;
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY, severity TEXT NOT NULL, rule_version TEXT NOT NULL,
    reason TEXT NOT NULL, opened_at TEXT NOT NULL, recovered_at TEXT,
    first_bad_sample INTEGER NOT NULL REFERENCES samples(id),
    opening_sample INTEGER NOT NULL REFERENCES samples(id),
    last_bad_sample INTEGER NOT NULL REFERENCES samples(id),
    recovery_sample INTEGER REFERENCES samples(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_payment ON events((1)) WHERE recovered_at IS NULL;
"""


def utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def utc_now():
    return datetime.now(timezone.utc)


def create_app(db_path=None, source_id=None, clock=utc_now) -> FastAPI:
    path = Path(db_path or os.environ.get("E2_DB_PATH", "payment.sqlite3"))
    source = source_id or os.environ.get("E2_SOURCE_ID", "payment-probe")

    def connect():
        db = sqlite3.connect(path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @asynccontextmanager
    async def lifespan(_app):
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect()) as db:
            db.executescript(SCHEMA)
        yield

    app = FastAPI(title="E2 Payment Collector", lifespan=lifespan)

    @app.post("/api/v1/payment-samples")
    def ingest(sample: PaymentSample):
        observed = utc_text(sample.observed_at)
        payload = (sample.source_id, observed, sample.ready_endpoints,
                   sample.probe_result, sample.latency_ms)
        key = (sample.agent_id, sample.boot_id, sample.seq)
        slot = int(sample.observed_at.timestamp() // SLOT_SECONDS)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                """SELECT source_id, observed_at, ready_endpoints, probe_result, latency_ms
                   FROM samples WHERE agent_id = ? AND boot_id = ? AND seq = ?""", key
            ).fetchone()
            if previous is not None:
                if tuple(previous) != payload:
                    raise HTTPException(409, "different payload for existing (agent_id, boot_id, seq)")
                return {"result": "duplicate"}

            now = clock()
            age = (now - sample.observed_at).total_seconds()
            if age < -SLOT_SECONDS:
                raise HTTPException(422, "observed_at is more than one slot ahead of collector time")
            latest = db.execute(
                "SELECT MAX(slot) FROM samples WHERE source_id = ? AND voted = 1", (source,)
            ).fetchone()[0]
            voted = (sample.source_id == source and age < STALE_SECONDS
                     and (latest is None or slot > latest))
            received = utc_text(now)
            saved = db.execute(
                """INSERT INTO samples(agent_id, boot_id, seq, source_id, observed_at,
                          ready_endpoints, probe_result, latency_ms, received_at, slot, voted)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*key, *payload, received, slot, voted),
            )
            if voted:
                apply_vote(db, saved.lastrowid, source, received)
            return {"result": "evaluated" if voted else "stored"}

    @app.get("/api/v1/payment-state")
    def payment_state():
        with closing(connect()) as db, db:
            db.execute("BEGIN")
            latest = db.execute(
                """SELECT observed_at, ready_endpoints, probe_result FROM samples
                   WHERE source_id = ? AND voted = 1 ORDER BY slot DESC LIMIT 1""", (source,)
            ).fetchone()
            events = [dict(row) for row in db.execute(
                """SELECT event_id, severity, opened_at, recovered_at, reason
                   FROM events ORDER BY opened_at DESC, rowid DESC"""
            )]
            last_observed = db.execute(
                "SELECT MAX(observed_at) FROM samples WHERE source_id = ?", (source,)
            ).fetchone()[0]

        status = "UNKNOWN"
        if latest:
            observed = datetime.fromisoformat(latest["observed_at"].replace("Z", "+00:00"))
            signal = classify(latest["ready_endpoints"], latest["probe_result"])
            if (clock() - observed).total_seconds() < STALE_SECONDS and signal != "unknown":
                if events and events[0]["recovered_at"] is None:
                    status = "DOWN"
                elif signal == "good":
                    status = "UP"
        return {"service_id": "paymentservice", "status": status,
                "last_observed_at": last_observed, "events": events}

    @app.get("/", include_in_schema=False)
    def dashboard():
        if not DASHBOARD.is_file():
            raise HTTPException(404, "dashboard file is unavailable")
        return FileResponse(DASHBOARD, media_type="text/html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()

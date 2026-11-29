"""Run from the repository root with uvicorn src.collector.main:app."""

import os
import sqlite3
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from src.collector import services
from src.collector.common import RETENTION
from src.collector.incidents import incident_router
from src.collector.paths import path_router
from src.collector.product import product_router
from src.collector.resources import resource_lifespan, resource_router
from src.collector.topology import topology_router
from src.collector.services import PaymentSample
from src.detection.payment import PAYMENT, STALE_SECONDS, classify

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard" / "overview.html"
PAYMENT_DASHBOARD = DASHBOARD.with_name("index.html")


def dashboard_page(path: Path) -> FileResponse:
    if not path.is_file():
        raise HTTPException(404, "dashboard file is unavailable")
    return FileResponse(path, media_type="text/html", headers={"Cache-Control": "no-cache"})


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
            db.executescript(SCHEMA + services.SCHEMA)
        async with resource_lifespan(connect, clock):
            yield

    app = FastAPI(title="E2 Payment Collector", lifespan=lifespan)

    app.include_router(topology_router(connect, clock, source))
    app.include_router(product_router(connect, clock))
    app.include_router(incident_router(connect, clock))
    app.include_router(resource_router(connect, clock))
    app.include_router(path_router(connect, clock, RETENTION))
    app.include_router(services.service_router(connect, clock, source))

    @app.post("/api/v1/payment-samples")
    def ingest(sample: PaymentSample):
        return services.ingest(connect, clock, source, PAYMENT, sample)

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
        return dashboard_page(DASHBOARD)

    @app.get("/topology", include_in_schema=False)
    def topology_dashboard():
        return dashboard_page(DASHBOARD.with_name("topology.html"))

    @app.get("/payment", include_in_schema=False)
    def payment_dashboard():
        return dashboard_page(PAYMENT_DASHBOARD)

    return app


app = create_app()

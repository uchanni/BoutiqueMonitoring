"""Observations of the public product detail flow, independent of service health checks."""
from contextlib import closing
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from src.collector.common import Count, Identifier, RETENTION, UtcTimestamp, utc_text

PRODUCT = "OLJCESPC7Z"
WINDOW = timedelta(minutes=5)
FRESHNESS = timedelta(seconds=15)
SCHEMA = """
CREATE TABLE IF NOT EXISTS product_samples (
    sample_id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL, boot_id TEXT NOT NULL, seq INTEGER NOT NULL,
    source_id TEXT NOT NULL, product_id TEXT NOT NULL, observed_at TEXT NOT NULL,
    finished_at TEXT NOT NULL, duration_ms REAL NOT NULL, http_status INTEGER,
    body_verified INTEGER NOT NULL, result TEXT NOT NULL, reason TEXT, received_at TEXT NOT NULL,
    UNIQUE(agent_id,boot_id,seq)
);
CREATE INDEX IF NOT EXISTS product_observed ON product_samples(observed_at, sample_id);
CREATE INDEX IF NOT EXISTS product_finished ON product_samples(finished_at);
"""
PAYLOAD_FIELDS = "source_id,product_id,observed_at,finished_at,duration_ms,http_status,body_verified,result,reason"


class ProductSample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: Identifier
    boot_id: Identifier
    seq: Count
    source_id: Literal["product-probe"]
    product_id: Literal["OLJCESPC7Z"]
    observed_at: UtcTimestamp
    finished_at: UtcTimestamp
    duration_ms: Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
    http_status: Annotated[int, Field(strict=True, ge=100, le=599)] | None
    body_verified: StrictBool
    result: Literal["success", "http_error", "invalid_body", "timeout", "transport_error"]
    reason: Annotated[str, Field(min_length=1, max_length=500)] | None

    @model_validator(mode="after")
    def consistent(self):
        if self.finished_at < self.observed_at:
            raise ValueError("Request finishes before its start")
        if self.result == "success":
            valid = self.http_status == 200 and self.body_verified and self.reason is None
        else:
            if self.result == "invalid_body":
                status_matches = self.http_status == 200
            elif self.result == "http_error":
                status_matches = self.http_status is not None and self.http_status != 200
            else:
                # A timeout or truncated stream can follow successful response headers.
                status_matches = self.http_status in (None, 200)
            valid = status_matches and not self.body_verified and self.reason and self.reason.strip()
        if not valid:
            raise ValueError("Request outcome disagrees with HTTP status, form verification or reason")
        return self


def product_state(db, end):
    """Return exactly what was received by end, ordered by request start across delayed delivery."""
    stamp = utc_text(end)
    bounds = (utc_text(end - RETENTION), stamp, stamp)
    row = db.execute(
        """SELECT sample_id,observed_at,finished_at,received_at,http_status,body_verified,
                  duration_ms,result,reason AS error
           FROM product_samples WHERE observed_at>=? AND finished_at<=? AND received_at<=?
           ORDER BY observed_at DESC,sample_id DESC LIMIT 1""", bounds
    ).fetchone()
    totals = db.execute(
        """SELECT count(*) AS attempts,count(CASE WHEN result!='success' THEN 1 END) AS failures,
                  max(CASE WHEN result!='success' THEN finished_at END) AS last_failure_at
           FROM product_samples WHERE finished_at>? AND finished_at<=? AND received_at<=?""",
        (utc_text(end - WINDOW), stamp, stamp),
    ).fetchone()

    status, reason = "UNKNOWN", "no_sample"
    if row is None:
        evidence = dict.fromkeys(("sample_id","observed_at","finished_at","received_at","http_status",
                                  "body_verified","duration_ms","result","error"))
    else:
        evidence = dict(row)
        evidence["body_verified"] = bool(row["body_verified"])
        if row["finished_at"] <= utc_text(end - FRESHNESS):
            reason = "stale"
        else:
            status = "SUCCESS" if row["result"] == "success" else "FAILURE"
            reason = "observed"
    return {"product_id": PRODUCT, "path": "/product/" + PRODUCT, "status": status, "reason": reason,
            **evidence, "window": {"seconds": int(WINDOW.total_seconds()), **dict(totals)}}


def product_router(connect, clock):
    router = APIRouter()

    @router.post("/api/v1/product-samples")
    def ingest(sample: ProductSample):
        key = (sample.agent_id, sample.boot_id, sample.seq)
        fields = (sample.source_id, sample.product_id, utc_text(sample.observed_at), utc_text(sample.finished_at),
                  sample.duration_ms, sample.http_status, int(sample.body_verified), sample.result, sample.reason)
        with closing(connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            now = clock()
            old = db.execute(
                f"SELECT {PAYLOAD_FIELDS},sample_id FROM product_samples WHERE agent_id=? AND boot_id=? AND seq=?", key
            ).fetchone()
            if old is not None:
                if tuple(old)[:-1] != fields:
                    raise HTTPException(409, "Different content for existing product sample key")
                return {"result": "duplicate", "sample_id": old["sample_id"]}
            if sample.finished_at > now + timedelta(seconds=5):
                raise HTTPException(422, "Observation exceeds allowed clock skew")
            if sample.observed_at < now - RETENTION:
                return {"result": "expired", "sample_id": None}
            record = db.execute(
                f"""INSERT INTO product_samples(agent_id,boot_id,seq,{PAYLOAD_FIELDS},received_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*key, *fields, utc_text(now))
            )
            return {"result": "stored", "sample_id": record.lastrowid}

    @router.get("/api/v1/product-state")
    def state(end: UtcTimestamp | None = None):
        with closing(connect()) as db:
            db.execute("BEGIN")
            now = clock()
            at = end or now
            if at > now or at < now - RETENTION:
                raise HTTPException(422, "Window end is outside retention")
            return product_state(db, at)

    return router

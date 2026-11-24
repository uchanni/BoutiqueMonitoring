"""Run synthetic E2 samples against a newly started Collector and an empty temporary DB."""

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient


def utc_stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat().replace("+00:00", "Z")


def utc_value(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.utcoffset() != timezone.utc.utcoffset(instant):
        raise AssertionError(f"UTC 시각이 필요합니다: {value}")
    return instant


def run_scenario(request, trace):
    # Each offset is a synthetic five-second slot. Multiple sends can share a slot.
    start = int(time.time()) // 5 * 5
    sequence = 0
    first_event = None
    recovered_at = None
    source = "payment-probe"
    sent_keys = set()

    def step(label, sample, expected):
        receipt = None
        if sample is not None:
            receipt = request("POST", "/api/v1/payment-samples", sample)
            sent_keys.add((sample["agent_id"], sample["boot_id"], sample["seq"]))
        state = request("GET", "/api/v1/payment-state", None)
        print(json.dumps({"kind": "synthetic", "step": label, "request": sample, "expected": expected,
                          "post_response": receipt, "read_at": utc_stamp(time.time()), "state": state},
                         ensure_ascii=False),
              file=trace, flush=True)
        assert state["service_id"] == "paymentservice", label
        assert state["status"] in {"UP", "WARN", "DOWN", "UNKNOWN"}, label
        events = state["events"]
        assert isinstance(events, list), label
        if expected == "empty":
            assert state["status"] == "UNKNOWN" and state["last_observed_at"] is None and not events, label
            return
        if state["last_observed_at"] is not None:
            utc_value(state["last_observed_at"])
        if expected in {"up", "no_event"}:
            assert not events and state["status"] != "DOWN", label
            if expected == "up":
                assert state["status"] == "UP" and state["last_observed_at"] is not None, label
            return

        nonlocal first_event, recovered_at
        assert len(events) == (2 if expected == "second_open" else 1), label
        for event in events:
            assert event["event_id"] and event["severity"] == "CRITICAL" and event["reason"], label
            utc_value(event["opened_at"])
        if first_event is None:
            first_event = (events[0]["event_id"], events[0]["opened_at"])
        original = events[-1]
        assert (original["event_id"], original["opened_at"]) == first_event, label
        if expected == "open":
            assert original["recovered_at"] is None and state["status"] == "DOWN", label
        elif expected == "unclosed":
            assert original["recovered_at"] is None, label
        else:
            assert utc_value(original["recovered_at"]) >= utc_value(original["opened_at"]), label
            if recovered_at is None:
                recovered_at = original["recovered_at"]
            assert original["recovered_at"] == recovered_at, label
            if expected == "closed":
                assert state["status"] == "UP", label
            elif expected == "second_open":
                newest = events[0]
                assert newest["event_id"] != first_event[0] and newest["recovered_at"] is None, label
                assert utc_value(newest["opened_at"]) >= utc_value(original["recovered_at"]), label
                assert state["status"] == "DOWN", label

    def send(slot, ready, result, expected, label, *, origin=source):
        nonlocal sequence
        sequence += 1
        observed = start + 5 * slot
        # Use current slots so the Collector can enforce freshness against its own clock.
        time.sleep(max(0, observed - time.time()))
        sample = {"agent_id": "synthetic-" + origin, "boot_id": "synthetic-boot", "seq": sequence,
                  "source_id": origin, "observed_at": utc_stamp(observed),
                  "ready_endpoints": ready, "probe_result": result,
                  "latency_ms": 2.0 if result == "success" else None}
        step(label, sample, expected)
        return sample

    step("빈 DB", None, "empty")
    send(0, 1, "success", "up", "정상 대조")
    failure = send(1, 0, "error", "no_event", "실패 1회")
    step("같은 표본 재전송", failure, "no_event")
    send(1, 0, "timeout", "no_event", "같은 주기 새 표본 키")
    send(1, 0, "error", "no_event", "다른 노드 A", origin="probe-a")
    send(1, 0, "error", "no_event", "다른 노드 B", origin="probe-b")
    send(2, 0, "error", "no_event", "지정 출발지 실패 2회")
    send(3, 0, "error", "no_event", "다른 출발지만 관측", origin="probe-b")
    send(4, 0, "timeout", "no_event", "지정 출발지 주기 누락")
    send(3, 0, "error", "no_event", "누락 주기의 지연 도착")
    send(5, 0, "error", "no_event", "누락 이후 실패 2회")
    send(6, None, "error", "no_event", "Ready 조회 결측")
    send(7, 0, "error", "no_event", "결측 이후 실패 1회")
    send(8, 0, "timeout", "no_event", "결측 이후 실패 2회")
    send(9, 0, "unknown", "no_event", "probe 관측 결측")
    send(10, 0, "error", "no_event", "probe 결측 이후 실패 1회")
    send(11, 0, "timeout", "no_event", "probe 결측 이후 실패 2회")
    send(12, 1, "error", "no_event", "Ready와 probe 불일치")
    send(13, 0, "error", "no_event", "주입 구간 실패 1회")
    send(14, 0, "timeout", "no_event", "주입 구간 실패 2회")
    send(15, 0, "error", "open", "3회째에 DOWN")
    send(16, 0, "timeout", "open", "중단 유지")
    success = send(17, 1, "success", "unclosed", "복구 후보 1회")
    step("같은 성공 재전송", success, "unclosed")
    send(17, 1, "success", "unclosed", "같은 주기 새 성공")
    send(18, 1, "success", "unclosed", "다른 출발지만 성공", origin="probe-b")
    send(19, 1, "success", "unclosed", "복구 후보 주기 누락")
    send(20, 1, "success", "closed", "연속 성공 2회에 동일 사건 복구")
    send(21, 1, "success", "closed", "복구 시각 유지")
    send(18, 0, "timeout", "closed", "복구 후 과거 실패 도착")
    send(22, 0, "error", "history", "재중단 실패 1회")
    send(23, 0, "error", "history", "재중단 실패 2회")
    send(24, 0, "error", "second_open", "별도 중단의 새 사건과 최신순 이력")
    return len(sent_keys)


def main():
    parser = argparse.ArgumentParser(description="임시 DB와 실제 Collector ASGI 앱으로 E2 합성 HTTP 테스트 (약 2분)")
    parser.add_argument("--trace", type=Path, help="단계별 요청·응답을 보존할 새 JSONL 파일")
    args = parser.parse_args()
    if not __debug__:
        parser.error("검사를 활성화하도록 Python의 -O 옵션을 해제하세요.")
    with TemporaryDirectory() as tmp:
        database = Path(tmp) / "acceptance.sqlite3"
        with patch.dict(os.environ, E2_DB_PATH=str(database), E2_SOURCE_ID="payment-probe"):
            from src.collector.main import app

        with TestClient(app) as client:
            def request(method, path, payload):
                response = client.request(method, path, json=payload)
                response.raise_for_status()
                return response.json()

            if args.trace:
                with args.trace.open("x", encoding="utf-8") as trace:
                    expected_rows = run_scenario(request, trace)
            else:
                expected_rows = run_scenario(request, sys.stdout)

        with closing(sqlite3.connect(database)) as db:
            count = db.execute("SELECT count(*) FROM samples").fetchone()[0]
            assert count == expected_rows, (count, expected_rows)
        print(f"PASS · 고유 표본 {count}건 저장 · 합성 중단 2회, 복구 1회 확인", file=sys.stderr)


if __name__ == "__main__":
    main()

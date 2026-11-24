# e2-payment-live-01 결제 Collector 실측

주입 구간의 DB 사건은 **0건**이고 정상 대조와 원복 후 API 상태는 모두 **UP**이었다. 주입 중에는 **UNKNOWN**이 관측되었다. 기대 규칙 `payment-down-v1`에 대응하는 사건을 놓쳤다. 사건 ID, 실제 사건의 규칙 버전, `opened_at`, `recovered_at` 및 두 판정 지연은 결측이다.

| 구간 | 표본 ID | 관측 UTC | Ready 수 · TCP |
|---|---|---|---|
| DB 최초 정상 | 1 | 2026-11-24T13:46:35.006000Z | 1 · success |
| 이번 실행 정상 대조 | 89–93 | 2026-11-24T13:53:55.002000Z ~ 2026-11-24T13:54:15.002000Z | 모두 1 · success |
| 주입 뒤 첫 표 | 94 | 2026-11-24T13:54:20.002000Z | 0 · success |
| 주입 중 11개 연속 표 | 95–105 | 2026-11-24T13:54:25.005000Z ~ 2026-11-24T13:55:15.002000Z | 모두 null · error |
| 원복 직후 2개 표 | 106–107 | 2026-11-24T13:55:20.001000Z ~ 2026-11-24T13:55:25.000000Z | 모두 0 · error |
| 원복 뒤 연속 성공 | 108–111 | 2026-11-24T13:55:30.005000Z ~ 2026-11-24T13:55:45.004000Z | 모두 1 · success |

T1은 2026-11-24T13:54:17.340874Z, T3는 2026-11-24T13:55:18.059162Z이다. 두 시각 사이에 Ready 0과 점검 실패가 함께 성립한 표는 0개였다. 원복 직후의 실패 두 표 다음에는 정상 표가 들어왔다. 세 표 연속 개방 조건이 성립하지 않아 Collector가 사건을 만들지 않았다. [실행 타임라인](../timeline.jsonl) · [주입 중 API·DB 조회](during-outage.json)

## 원자료

`kind-boutique-e2-rdvsny`의 `monitoring/collector-867f8f79cc-njfjf`에서 `/data/payment.sqlite3`을 SQLite URI `mode=ro`, `PRAGMA query_only=ON`으로 열고 한 읽기 트랜잭션에서 두 테이블의 모든 열을 보존했다. 표본 111행, 사건 0행이며 내보낸 시각은 2026-11-24T13:55:47.451994Z이다. 표본 89 전은 준비 이력이다. `received_at`은 UTC, `latency_ms`는 밀리초다.

[전체 표본](samples.jsonl) · [사건 원본](events.json) · [정상 API](baseline.json) · [상태 전이](state-transitions.jsonl) · [원복 후 API](restored.json)

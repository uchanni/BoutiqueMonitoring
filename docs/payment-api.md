# 결제 서비스 중단 실험의 API 계약

첫 구현에서 수집·저장·대시보드·검증 담당자가 함께 사용하는 형식이다. 범위는 `paymentservice` 하나다. 아래 값은 형식을 보여주기 위한 합성 예시다.

## Agent → Collector

`POST /api/v1/payment-samples`로 5초 주기마다 결제 서비스의 Ready 엔드포인트 수와 독립 TCP 점검 결과를 한 건으로 전송한다.

```json
{
  "agent_id": "agent-worker-1",
  "boot_id": "example-boot-1",
  "seq": 42,
  "source_id": "payment-probe",
  "observed_at": "2026-11-24T09:00:05Z",
  "ready_endpoints": 1,
  "probe_result": "success",
  "latency_ms": 3.6
}
```

- Agent가 부여한 `(agent_id, boot_id, seq)`는 표본 하나를 식별한다. 같은 표본을 재전송할 때 세 값과 본문을 보존한다. 수신 시각은 Collector가 기록한다.
- `ready_endpoints`는 조회가 성공했을 때 0 이상의 정수다. 조회에 실패하면 `null`이다. `probe_result`는 `success`, `error`, `timeout`, `unknown` 중 하나다. `latency_ms`는 밀리초 단위이며 측정값이 없으면 `null`이다.
- 지정된 독립 출발지의 기본 ID는 `payment-probe`다. E2에서는 동일한 5초 관측 주기의 중복이나 다른 출발지의 표본이 연속 실패·복구 횟수를 증가시키지 않는다. [상태 전이 규칙](../PRD.md#판정-규칙의-시작값)

## Collector → 대시보드

`GET /api/v1/payment-state`는 현재 상태와 최근 사건을 반환한다. 새 DB에서 관측 전의 응답 예시는 다음과 같다.

```json
{
  "service_id": "paymentservice",
  "status": "UNKNOWN",
  "last_observed_at": null,
  "events": []
}
```

`status`는 `UP`, `WARN`, `DOWN`, `UNKNOWN` 가운데 하나다. 각 사건에는 `event_id`, `severity`, `opened_at`, `recovered_at`, `reason`이 들어간다. 사건은 최근 발생 순으로 정렬한다. 열린 사건의 복구 시각은 `null`이며 복구 후 같은 ID에 UTC 시각을 채운다. 웹 화면의 마지막 갱신 시각과 표본의 마지막 관측 시각은 별도로 표시한다.

## 결제 표본과 사건 보존

Collector는 표본의 관측 시각과 사건의 복구 시각을 UTC로 비교한다. 7일 경계에 있는 값은 보존하고, 그보다 오래된 새 입력에는 `expired`를 반환한다. 열린 사건과 최근 7일 안에 닫힌 사건은 발생·복구 판정에 쓰인 원표본을 함께 보존한다. 이미 보존 중인 동일 표본의 재전송은 `duplicate`이며, 정리 후에도 이전 표본 ID를 재사용하지 않는다. [보존 경계와 재시작 검증](../src/collector/test_payment_retention.py)

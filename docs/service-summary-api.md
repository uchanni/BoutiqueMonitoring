# 10개 서비스 가용성 요약 API

Collector는 독립 출발지 `payment-probe`에서 5초마다 측정한 Ready 엔드포인트 수와 점검 결과를 한 표본으로 받는다. 대상 서비스·측정 방식·Service 포트는 Agent와 Collector가 같은 카탈로그에서 읽는다. `frontend`는 포트 80에서 HTTP `GET /_healthz`의 2xx 응답을, 나머지 아홉 서비스는 TCP 연결 성공을 확인한다. [대상 카탈로그](../src/agent/service_catalog.py) · [PRD 판정 규칙](../PRD.md#판정-규칙의-시작값)

## 표본 전송

결제는 기존 `POST /api/v1/payment-samples`로 전송한다. 나머지 아홉 서비스는 `POST /api/v1/service-samples`로 전송한다. 아래는 frontend의 **합성 요청 예시**다. [기존 결제 계약](payment-api.md)

```json
{
  "service_id": "frontend",
  "agent_id": "availability-agent",
  "boot_id": "boot-a",
  "seq": 21,
  "source_id": "payment-probe",
  "observed_at": "2026-11-26T00:00:10Z",
  "ready_endpoints": 1,
  "probe_result": "success",
  "latency_ms": 4.2
}
```

- Agent는 한 기동 안에서 10개 서비스 전체에 서로 다른 `seq`를 부여한다. 두 POST에 걸쳐 정규화한 본문과 `(agent_id, boot_id, seq)`가 같으면 `{"result":"duplicate"}`다. 같은 키로 대상이나 측정값을 바꾸면 HTTP 409다.
- `observed_at`은 UTC ISO 8601 시각이다. Collector가 별도로 `received_at`을 부여한다. `ready_endpoints`는 0 이상의 정수, 확인하지 못한 경우 `null`이다. 새 입력에서 `success`에는 유한한 0 이상의 `latency_ms`가 필요하다. `error`, `timeout`, `unknown`에는 `null`을 쓴다. 불일치, 미등록 서비스, 새 POST의 `paymentservice`는 HTTP 422다.
- 지정 출발지에서 관측 나이가 15초 미만이고 서비스의 마지막 판정 슬롯 이후에 도착한 첫 표본은 `evaluated`다. 슬롯은 UTC 기준 5초 단위다. 같은 슬롯의 추가 시도, 늦은 표본, 다른 출발지는 `stored`로 남는다. Collector보다 5초 넘게 앞선 관측은 HTTP 422다.
- 새 아홉 서비스는 서비스별로 같은 Agent 기동의 순번이 증가할 때 판정한다. 새 기동은 연속 횟수를 새로 시작하고, 이미 교체된 기동의 추가 표본은 저장만 한다. 관측 후 7일을 초과한 미등록 표본은 `expired`로 처리한다. 이미 보존 중인 표본을 같은 키·본문으로 재전송하면 `duplicate`를 반환한다.

## 요약 조회

`GET /api/v1/services/summary`는 한 SQLite 읽기 트랜잭션에서 다음 값을 반환한다.

| 필드 | 의미 |
|---|---|
| `generated_at`, `window_start`, `window_end` | 조회 UTC 시각과 통신 통계의 시작·끝. 끝은 조회 시각과 같다. |
| `counts` | `UP`, `WARN`, `DOWN`, `UNKNOWN`별 정수 건수. 합계는 항상 10이다. |
| `product_check` | 대표 상품 페이지의 최신 조회 결과와 최근 5분 실패·시도 수. |
| `services[]` | 카탈로그의 10행. 관측 전에도 각 대상의 상태는 `UNKNOWN`이다. |

각 행의 `service_id`, `method` (`http` 또는 `tcp`), `port`, `source_id`는 점검 대상을 식별한다. `status`와 `reason`은 현재 판정과 사람이 읽을 근거다. `last_observed_at`은 `sample.observed_at`과 같다. `sample`은 가장 최근 판정에 사용한 지정 출발지의 원표본이다. 판정 표본이 하나도 없으면 가장 최근 지정 출발지 원표본을 반환하며, 원표본도 없으면 두 필드는 `null`이다. `event_id`와 `rule_version`에는 열린 가용성 사건이 있을 때만 값이 들어간다.

| 조건을 평가하는 순서 | 상태 |
|---|---|
| 유효한 표본 없음, 관측 나이 ≥15초, Ready 수와 점검 결과 결측·불일치 | `UNKNOWN` |
| 유효한 표본이 있고 열려 있는 가용성 사건이 있음 | `DOWN` |
| Ready 0과 실패가 함께 관측됐으나 연속 3회 미달 | `UNKNOWN` |
| Ready ≥1과 점검 성공, 관련된 현재 CPU·경로 경고가 있음 | `WARN` |
| Ready ≥1과 점검 성공 | `UP` |

지정 출발지의 연속 세 슬롯에서 Ready 0과 `error` 또는 `timeout`이 함께 관측되면 CRITICAL 사건 하나를 연다. 같은 서비스의 두 연속 슬롯에서 Ready ≥1과 `success`를 관측하면 같은 사건 ID에 복구 시각을 쓴다. 첫 성공까지는 열린 사건이 유지된다. 불확실한 표본과 빠진 슬롯은 연속 횟수를 끊는다. 결제 행은 E2의 `payment-down-v1` 사건을 직접 읽고 나머지는 `service-down-v1`을 사용한다.

### WARN 근거 조회

각 행의 `warnings`는 현재 확인되는 관련 경고의 배열이다. 근거가 없으면 `[]`다. 가용성이 `DOWN` 또는 `UNKNOWN`인 행에서도 같은 시점의 독립적인 경고는 배열에서 확인할 수 있다. 각 경고에는 `kind`, `reason`, `rule_version`, `event_id`, `sample_id`가 있다. 이 `sample_id`는 `kind`에 해당하는 원자료에서 찾는다.

| `kind` | 추가 필드 | 역추적 |
|---|---|---|
| `cpu` | `node_id`, `pod_uid`, `container_name`, `cpu_observed_at`, `utilization_pct` | `GET /api/v1/cpu-state`의 컨테이너 및 사건, `GET /api/v1/cpu-history?service_id=frontend`의 같은 표본 ID |
| `path` | `source_id`, `source_pod_uid`, `destination_id`, `method`, `port`, `observed_at`, `result`, `latency_ms`, `status` | `GET /api/v1/path-state`의 경로·열린 사건, `GET /api/v1/path-history?source_id=checkoutservice`의 같은 표본 ID |

CPU 경고에는 최신 노드 스냅샷의 해당 Pod UID·컨테이너 기동에 열린 과부하 사건이 필요하다. 노드의 Heartbeat 유효성은 CPU 상태 규칙을 따르고, 요약에서는 스냅샷 시각과 kubelet CPU 측정 시각 각각에 15초 미만 조건을 적용한다. 경로 경고는 출발지와 목적지 중 카탈로그에 등록된 서비스에 연결한다. 각 열린 규칙에서 최신 유효 표본이 15초 미만이며 지연은 `WARN`, 실패는 `FAILED`로 확인되는 경우에만 포함한다. 경로 실패가 단독으로 서비스 가용성 사건을 열지는 않는다. [CPU 규칙](resource-api.md) · [경로 규칙](path-api.md)

### 15분 통계

각 서비스 행은 `(window_start, window_end]` 안에 관측된 지정 출발지의 원표본으로 통계를 계산한다. 별도의 경로 probe 표본은 경로 API에서 조회한다. 동일 키 재전송은 한 번만 반영한다. 서로 다른 키의 실제 시도는 같은 슬롯에 있거나 늦게 도착해도 기간 통계에 포함한다.

| 필드 | 계산 |
|---|---|
| `attempt_count`, `success_count`, `error_count`, `timeout_count` | 시도는 성공 + 오류 + Timeout. `unknown`은 시도에서 제외한다. |
| `error_rate` | (오류 + Timeout) / 시도. 범위는 0–1이고 시도가 없으면 `null`이다. |
| `p95_ms` | 성공한 표본 중 지연값이 있는 N건을 오름차순 정렬한 뒤 ⌈0.95 × N⌉번째 값(ms). N=0이면 `null`이다. |

## 가용성 원표본 재조회

`GET /api/v1/services/{service_id}/samples/{sample_id}`는 요약의 `sample`과 같은 객체를 반환한다. 필드는 `sample_id`, `service_id`, `agent_id`, `boot_id`, `seq`, `source_id`, `observed_at`, `received_at`, `ready_endpoints`, `probe_result`, `latency_ms`, `voted`다. `voted`는 해당 표본이 상태 판정에 참여했으면 1, 저장만 했으면 0이다. 서비스와 ID의 조합이 없거나 보존 기간이 지나 삭제된 표본은 HTTP 404다.

일반 가용성 표본의 보존 기간은 관측 시각 기준 7일이다. 열린 사건과 복구 후 7일 이내인 사건의 근거 표본에는 예외를 적용한다. `GET /api/v1/incidents?kind=availability`에서 대상 서비스 사건의 `opening.sample_ids`와 `recovery.sample_ids`를 읽고 각 ID로 위 상세 경로를 조회한다. [사건 근거 보존](incidents-api.md)

## 상품 상세 페이지 관측

같은 요약 응답의 `product_check`에서 상품 조회 결과를 읽는다. `monitoring/product-probe`가 5초 간격으로 frontend의 `GET /product/OLJCESPC7Z`를 요청한다. HTTP 200과 해당 상품 ID의 숨은 입력 필드를 모두 확인하면 `SUCCESS`다. HTTP 오류, 본문 불일치, 시간 초과, 연결 오류는 `FAILURE`로 표시한다. 독립적인 서비스 가용성 집계의 분모는 10개다. 상품 조회 실패만으로 특정 서비스나 연결을 장애로 판정하지 않는다.

| 필드 | 화면에서 읽는 법 |
|---|---|
| `status`, `reason` | 최근 관측은 `SUCCESS` 또는 `FAILURE`. 완료 후 15초 이상이면 `UNKNOWN/stale`, 한 건도 없으면 `UNKNOWN/no_sample`. |
| `http_status`, `result`, `body_verified`, `error` | 받은 HTTP 코드, 요청 결과, 상품 ID 확인 여부, 실패 근거. 응답 헤더를 받기 전에 실패하면 HTTP 코드는 `null`. |
| `sample_id`, `observed_at`, `finished_at`, `received_at`, `duration_ms` | 수집기 표본 번호, 요청 시작·완료·수신 UTC 시각, 요청 경과 시간(ms). |
| `window` | 최근 300초 동안 완료되어 조회 시각까지 수신한 시도 수, 실패 수, 마지막 실패 완료 시각. 최신 조회가 성공해도 직전 실패는 창 안에 남는다. |

`GET /api/v1/product-state?end=<UTC>`는 해당 시각까지 완료·수신된 표본으로 동일한 객체를 반환한다. 늦은 전송이 최신 판정을 덮어쓰지 않도록 요청 시작 순서로 가장 최근 표본을 선택한다. Agent는 `POST /api/v1/product-samples`에 원표본을 보내고 Collector는 `(agent_id, boot_id, seq)`로 재전송을 제거한다. 상품 페이지 관측에도 7일 보존 정책을 적용한다.

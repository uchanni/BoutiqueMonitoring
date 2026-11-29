# 통합 장애·복구 사건 API

`GET /api/v1/incidents`는 가용성, CPU, 경로, 노드 탐지기가 같은 SQLite DB에 저장한 사건을 한 시점에 읽는다. 서비스 중단만 보려면 `GET /api/v1/incidents?kind=availability`를 사용한다. 이 필터는 추이 화면의 서비스 선택과 독립적이다.

## 응답 범위

| 필드 | 계약 |
|---|---|
| `generated_at` | Collector의 조회 시각(UTC ISO 8601). |
| `open_count`, `open` | 조건에 맞는 열린 사건 수와 전체 목록. 발생 시각 내림차순이며 발생일 제한이 없다. |
| `recovered_count` | 조회 시각 기준 최근 7일 안에 복구된 사건의 전체 수. 기간의 양 끝을 포함한다. |
| `recent_recovered` | 해당 기간 내 사건 중 복구 시각 내림차순으로 최대 10건. 같은 시각이면 `event_id` 오름차순이다. 열린 사건의 동률도 같은 방식으로 정렬한다. |

`kind`는 생략하거나 `availability`, `cpu`, `path`, `node` 중 하나를 지정한다. 필터를 **집계·정렬·10건 제한 전에** 적용한다. 예를 들어 최근 복구 10건이 모두 노드 사건이어도 가용성 필터에서는 같은 7일 안의 가용성 사건을 볼 수 있다. 빈 결과는 HTTP 200과 개수 0, 빈 배열로 반환한다. 지원하지 않는 필터는 HTTP 422다.

## 사건과 근거

항목은 `event_id`, `kind`, `severity`, `target`, `service_ids`, `opened_at`, `recovered_at`, `rule_version`, `opening`, `recovery`를 가진다. `event_id`, UTC 발생·복구 시각, 당시 심각도와 규칙 버전은 탐지기가 기록한 값이다. 복구하면 같은 ID가 복구 목록에 나타난다. `opening`과 `recovery`는 각각 한국어 판정 근거 `summary`와 시간순 원표본 ID 배열 `sample_ids`를 담는다. 열린 사건의 `recovered_at`과 `recovery`는 모두 `null`이다.

| `kind`와 규칙 | `target`, `service_ids` | 발생·복구 근거 |
|---|---|---|
| `availability` · `payment-down-v1`, `service-down-v1` | 서비스 이름과 해당 서비스 1개 | 출발지별 다른 5초 슬롯에서 Ready 0개와 HTTP/TCP 실패 3회, 복구는 Ready 1개 이상과 성공 2회. 각 원표본의 Ready 수와 점검 결과를 표시한다. |
| `cpu` · `cpu-overload-v1` | 서비스·Pod UID·컨테이너, 해당 서비스 1개 | CPU limit 대비 사용률 80% 이상 3회, 복구는 70% 미만 2회. 당시 컨테이너 원표본의 사용률(%)을 표시한다. |
| `path` · `path-latency-v1`, `path-failure-v1` | 출발지 → 목적지와 TCP 포트, 카탈로그에 속한 양 끝 서비스 | 지연은 성공 지연 250 ms 초과 3회, 실패는 오류 또는 Timeout 3회. 두 규칙 모두 임계값 이하 성공 2회로 복구한다. 화면에 각 원표본의 지연(ms) 또는 실패 결과를 표시한다. 목적지가 같아도 두 규칙의 사건 ID는 별개다. |
| `node` · `heartbeat-v1` | 노드 이름, 장애 발생 시 동결한 배치에서 확인된 `boutique` 서비스 목록 | 마지막 유효 Heartbeat 수신 뒤 20초 이상 지나면 Suspected다. 실제 경과 초와 마지막 수신을 표시한다. 복구 근거는 새 유효 Heartbeat 2회의 수신 시각이다. |

CPU 사건에서 `closure_reason`은 열린 동안 `null`이다. 같은 컨테이너에서 정상 표본 2회로 복구하면 `cpu_recovered`, 이전 Pod의 교체가 확인되면 `pod_replaced`다. 두 경우 모두 같은 `event_id`의 `recovered_at`에 Collector가 종료를 판정한 UTC 시각을 기록한다. 교체 시 화면은 이를 **종료 시각**으로 표시한다. `recovery.sample_ids`는 빈 배열이며, `closure_evidence`에 이전·새 Pod UID, 전체 Pod 목록의 관측 시각과 Kubernetes resourceVersion, 수집 Agent의 표본 식별자가 들어 있다. [Pod 교체 근거](cpu-inventory.md)

원표본 ID는 사건 종류별 저장소에서 찾는다. 가용성은 `GET /api/v1/services/{service_id}/samples/{sample_id}`에서, CPU와 경로는 각각 `cpu-history`, `path-history`에서 확인한다. 노드 Heartbeat의 당시 수신값은 `node-state`의 사건에도 동결되어 있다. [가용성](service-summary-api.md) · [CPU](resource-api.md) · [경로](path-api.md) · [노드](node-api.md)

기존 가용성 사건에는 첫 실패·발생·최종 복구 표본 ID가 직접 저장되어 있다. 중간 실패와 첫 복구 표본은 같은 서비스·출발지의 해당 5초 슬롯에서 판정에 채택된 원표본을 조회해 연결한다. 새 아홉 서비스에는 기존 규칙과 같은 기동 조건도 적용한다. 사건에 ID만 남고 원자료가 사라졌다면 저장된 ID를 보존하고 확인 가능한 측정 수와 결측을 표시한다. 확인할 ID가 없으면 배열은 비어 있다. 과거 노드 사건에 배치 근거가 없으면 `service_ids=[]`와 ‘발생 시 배치 기록 결측’이 함께 반환된다. 배치가 확인됐고 대상 Pod가 없었다면 ‘대상 서비스 없음’이다.

10개 서비스 모두 가용성 사건이 열려 있는 동안 발생 표본 3개를 보존한다. 복구 시 같은 사건 ID에 복구 표본 2개가 연결되며, 발생·복구 표본은 복구 후 7일 경계까지 상세 API로 조회할 수 있다. 이후 정리 작업이 사건을 삭제하면 각 표본에 일반 7일 보존 정책이 적용된다. 수정 전 이미 정리된 근거는 계속 결측으로 표시된다. [기존 DB 및 경계값 검증](../evidence/experiments/service-retention-synthetic-01/README.md)

## 실험 자료로 대조한 예시

E2 사건 `415adeb0-d292-4a38-81cb-4ae2ef0cc8c8`의 발생 원표본은 `[122, 123, 124]`, 복구 원표본은 `[128, 129]`다. 앞선 실환경에서 보존한 사건·원표본을 임시 SQLite에 복원해 공개 API 응답과 대조했다. 같은 검증에서 E1 CPU의 첫 발생 값 99.537%, E3의 첫 지연 350.535 ms, E4의 연속 Timeout 3회, E5 워커의 마지막 Heartbeat 이후 20.969초와 당시 결제 배치를 확인한다. 측정 수치는 요약에서 통상 소수 셋째 자리까지 표시한다. [E2 원자료](../evidence/experiments/e2-payment-live-02/collector/audit.md) · [대조 테스트](../src/collector/test_incidents.py)

재현 명령은 저장소 루트에서 `python -m unittest -v src.collector.test_incidents`이다. 기간 경계, 정렬·필터·상한, 불완전한 구버전 근거와 신규 서비스 사건의 복구는 별도의 합성 입력으로 검증한다.

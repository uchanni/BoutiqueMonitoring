# 노드·Pod 리소스 수집 계약

노드별 DaemonSet이 5초마다 Heartbeat를 보내고, 별도로 노드와 Online Boutique 앱 10개의 Pod 통계를 전송한다. 결제 가용성 점검과 기존 결제 API는 계속 동작한다. 아래 예시는 개발용이며 실측 자료는 검증 보고서에 따로 기록한다.

## 쓰기

두 POST 경로의 공통 JSON 필드는 `agent_id`, `boot_id`, `seq`, `node_id`, `observed_at`(UTC)이다. 이 Agent에서는 agent_id가 노드 이름이고 boot_id는 기동마다 바뀐다. seq는 기동 내 메시지마다 증가한다. 재전송은 동일 키와 본문을 유지하고 Collector가 수신 시각을 부여한다.

- `POST /api/v1/heartbeats`는 공통 필드만 받는다. 메트릭 조회 실패도 Heartbeat 전송을 막지 않는다.
- `POST /api/v1/resource-snapshots`는 공통 필드와 `resources` 배열을 받는다. 배열은 해당 노드의 한 시점 관측 목록이다. 레코드 필드는 `scope`(node/pod), `namespace`, `service_id`, `pod_uid`, `pod_name`, `cpu_cores`, `memory_bytes`, `rx_bytes`, `tx_bytes`, `rx_bytes_per_second`, `tx_bytes_per_second`다. 노드의 Pod 식별 필드는 null이다. Pod는 네임스페이스와 UID로 구분한다. 전체 조회 실패 시 정상 빈 목록을 만들지 않는다.
- CPU는 코어, 메모리는 working set 바이트, 네트워크는 누적 바이트와 초당 변화량이다. 사용할 수 없는 값은 null로 보낸다. 변화량은 동일한 대상에서 시간차가 있는 원시 카운터를 두 번 읽은 후 계산한다. 첫 관측, 카운터 리셋, 새 UID의 첫 관측은 해당 속도를 결측 처리한다.
- 같은 키·내용은 멱등 처리하고 같은 키에 내용이 다르면 충돌로 반환한다. 늦게 도착한 표본은 이력에만 남긴다. Heartbeat 신선도는 유효한 새 표본으로 갱신한다.

노드와 Pod의 `rx_bytes_per_second`, `tx_bytes_per_second`는 kubelet 기본 인터페이스의 실제 두 관측 사이의 평균 B/s다. `network_interval_start`와 `network_interval_end`가 가리키는 구간을 사용한다. 한 방향만 유효하면 다른 방향은 null이다.

| `network_rate_status` | 조회할 때의 의미 |
|---|---|
| `measured` | 원시 시각이 전진해 새 구간의 평균을 계산했다. 시각이 전진하고 카운터가 같으면 0 B/s도 유효한 실측이다. |
| `reused` | 원시 시각과 누적 값이 반복되어 직전 구간 평균을 다시 표시했다. 원래 구간의 시작·끝은 그대로이며 종료 이후 최대 20초까지다. |
| `unavailable` | 쓸 수 있는 구간이 없어 양쪽 속도와 구간 시각이 null이다. |
| null | 구버전 Agent가 구간 메타데이터를 보내지 않은 행이다. |

Agent는 같은 대상의 UID(노드는 노드 ID), kubelet `startTime`, 기본 인터페이스 이름이 모두 일치할 때 두 카운터를 연결한다. 두 원시 시각의 간격은 최대 30초, 구간 끝에서 스냅샷 관측까지의 시간은 0~20초로 제한한다. 두 값은 이 프로젝트의 설계값이다. 독립적인 네트워크 측정 횟수를 셀 때는 `measured`만 센다. 이력 조회에서도 20초 기준은 해당 스냅샷의 관측 시각에 적용된다.

## 읽기

`GET /api/v1/resources/latest`의 응답은 `{"nodes": [...], "resources": [...]}`이다. nodes 항목은 node_id, last_heartbeat_at(UTC 또는 null), status(`HEALTHY`, `SUSPECTED`, `UNKNOWN`)를 담는다. resources 항목은 쓰기 레코드에 node_id와 observed_at을 더한 값이다. 노드별 최신 스냅샷을 선택해 현재 Pod 목록을 구성한다. 관측 공백은 화면에 시각과 함께 표시한다. 마지막 유효 수신 후 20초가 지나면 중앙 타이머가 노드 상태를 SUSPECTED로 바꾸고 WARNING 사건을 연다. 유효한 새 Heartbeat 두 건이 들어오면 같은 사건을 닫는다. 이 규칙으로 관측 단절과 회복을 판정한다.

`GET /api/v1/resources/history`는 node_id, service_id, pod_uid, start, end로 필터링한다. 시간은 UTC, 구간은 시작 포함·끝 미포함이다. 응답의 resources 배열은 시간순이며 단위는 최신 조회와 같다. 보존 기간은 PRD에 지정한 7일이다.

기본 화면 `/`에서 리소스 화면 `/resources`와 결제 화면 `/payment`로 이동할 수 있다. 여러 Pod가 있으면 실제 Pod의 UID와 관측 시각을 추적할 수 있어야 한다. 리소스가 관측됐다는 이유만으로 서비스의 UP을 선언하지 않는다.

## 앱 컨테이너의 CPU

E1을 지원하는 Agent는 스냅샷 최상위에 `container_cpu` 배열을 함께 보낸다. 각 행의 식별 필드는 `namespace`, `service_id`, `pod_uid`, `pod_name`, `container_name`이다. `container_started_at`은 kubelet이 보고한 컨테이너 기동 시각이고 `cpu_observed_at`은 해당 컨테이너의 CPU 측정 시각이다. 두 시각을 Agent 전송 시각과 구별해야 같은 측정을 두 번 세거나 재시작 전후의 값을 이어 붙이지 않는다.

`cpu_cores`와 `cpu_limit_cores` 단위는 모두 코어다. 예를 들어 limit이 200m인 컨테이너가 0.16코어를 사용하면 사용률은 80%다. limit이 없거나 쓸 수 있는 CPU 관측이 없으면 사용률은 null이다. 기존 Agent는 이 배열을 생략할 수 있다.

- `GET /api/v1/cpu-state`에서 현재 컨테이너별 사용률과 CPU 판정, CPU 사건 이력을 확인한다. NORMAL은 CPU 규칙의 상태다. 결제의 가용성은 결제 API에 표시한다.
- `GET /api/v1/cpu-history`에서 `service_id`, `start`, `end`로 실험 구간의 표본을 조회한다. 컨테이너의 원시 측정값, CPU 한도, Agent 표본 식별자와 관측·수신 시각을 사용해 화면에 표시된 수치를 다시 계산할 수 있다.

Pod가 교체된 CPU 사건은 `cpu-state.events`에 이전 UID와 원래 사건 ID로 남는다. `GET /api/v1/cpu-history?service_id=frontend`의 `replacements`에는 조회 기간에 **종료된** 교체 사건과 당시 전체 Pod 목록의 근거가 담긴다. 같은 요청의 `samples`는 측정 시각 기준이다. [수집 필드와 판정 조건](cpu-inventory.md) · [사건 API](incidents-api.md)

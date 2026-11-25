# 노드 관측 단절과 복구 근거

`GET /api/v1/node-state`는 `nodes`와 최신 사건부터 정렬한 `events`를 반환한다. 노드 이름은 Heartbeat와 리소스 스냅샷의 `node_id`와 같다. 모든 시각은 UTC다.

| 필드 | 의미 |
|---|---|
| `nodes[].status`, `last_heartbeat_at` | `UNKNOWN`, `HEALTHY`, `SUSPECTED` 중 하나와 마지막 유효 Heartbeat의 Collector 수신 시각. 유효 수신 전에는 시각이 null이다. |
| `nodes[].last_heartbeat`, `recovery_count` | 마지막 유효 표본의 ID·Agent·기동·일련번호·관측 및 수신 시각, 복구를 기다리는 동안 확보한 유효 표본 수(0 또는 1). 구버전에 상세 근거가 없으면 표본은 null이다. |
| `events[].event_id`, `node_id`, `rule_version`, `severity` | 사건 ID, 대상 노드, `heartbeat-v1`, `WARNING`. |
| `last_heartbeat_at`, `opened_at`, `recovered_at` | 사건 개방 직전 유효 수신 시각, Collector의 개방 판정 시각, 복구 판정 시각. 열린 사건의 복구 시각은 null이다. |
| `placement_known`, `placement_snapshot`, `placement_observed_at` | 개방 당시 해당 노드의 최신 유효 스냅샷 존재 여부, 그 스냅샷의 메시지 ID·Agent·기동·일련번호·관측 및 수신 시각, 배치 관측 시각. |
| `affected_services` | 그 스냅샷에 있던 앱 Pod마다 `service_id`, `pod_uid`, `pod_name`, `namespace`를 한 행으로 보존한다. `placement_known=true`와 빈 배열은 앱 Pod 0개를 확인한 경우다. `false`와 빈 배열이면 당시 배치는 미확인이다. |
| `opening_sample_ids`, `opening_heartbeat` | 20초 만료의 기준이 된 마지막 유효 Heartbeat의 ID와 표본 사본. 개방 시각은 마지막 수신으로부터 20초가 지난 뒤 Collector가 실제 판정한 시각이다. |
| `recovery_sample_ids`, `recovery_heartbeats`, `recovery_evidence_complete` | 사건을 닫은 유효 표본 ID와 사본을 수신 순서로 보존한다. 두 표본을 모두 확인할 수 있으면 `true`다. |

사건 저장과 배치 동결은 같은 SQLite 쓰기 트랜잭션에서 수행한다. 나중에 Pod가 다른 노드로 이동해도 사건의 배치는 개방 당시 값을 유지한다. 서비스의 실제 중단·복구 시각은 결제 probe와 실제 주문 결과에서 각각 확인한다.

`GET /api/v1/node-history?node_id=e5-worker-b&start=2026-11-25T00:00:00Z&end=2026-11-25T00:10:00Z`는 해당 조건에 맞는 `heartbeats` 배열을 반환한다. 필터는 각각 선택 사항이며 관측 시각 기준 시작 포함·끝 제외다. 행에는 `sample_id`, `agent_id`, `boot_id`, `seq`, `node_id`, `observed_at`, `received_at`, `accepted`가 있다. 표본 ID는 Heartbeat 이력과 노드 사건 근거 사이에서 공통으로 사용한다.

- `accepted=true`는 노드의 신선도를 갱신한 표본이다. 수신 시 이미 20초 이상 지난 표본, 종료된 기동의 지연 표본, 현재 Heartbeat의 관측 시각이나 일련번호가 전진하지 않은 표본은 `false`로 이력에 남는다.
- 같은 메시지의 재전송은 기존 한 행으로 처리한다. 노드가 `SUSPECTED`이면 같은 기동에서 유효 표본 두 건이 연속 수신될 때 기존 사건이 닫힌다. 첫 건 수신 뒤 다시 20초가 지나거나 기동이 바뀌면 복구 횟수는 0부터 센다.
- 원시 Heartbeat의 보존 기간은 7일이다. 사건에 동결한 표본 사본은 해당 사건과 함께 보존한다. 구버전 이력에서 당시 채택 여부를 확인할 수 없으면 `accepted=null`이다. 배치 근거 없이 저장된 과거 사건은 `placement_known=false`로 표시한다.

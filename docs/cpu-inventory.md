# CPU 사건의 Pod 교체 증거

`resource-snapshots`의 선택적 최상위 필드 `pod_inventory`는 다음 형태다.

```json
{"namespace":"boutique","resource_version":"12345","observed_at":"2026-11-30T01:02:03.000Z","pods":[{"pod_uid":"uid-new","pod_name":"frontend-new","service_id":"frontend","created_at":"2026-11-30T01:01:41Z","node_id":"worker-b","phase":"Running","terminating":false,"container_names":["server"]}]}
```

각 노드 Agent가 인증된 Kubernetes API에서 field/label selector 없이 boutique 네임스페이스의 전체 PodList를 읽는다. 목록 요청을 시작한 UTC를 observed_at으로 사용한다. 모든 UID를 포함하며 서비스가 대상 10개 밖이면 service_id는 null, 미배치 Pod는 node_id=null이다. resource_version은 Kubernetes의 불투명 문자열이다. continue가 남은 페이지, 잘못된 목록, 권한·통신 오류는 교체 근거로 쓰지 않는다. 이전 Agent가 보낸 필드 누락도 동일하다. CPU/자원 통계 자체는 종전처럼 송신 노드에 한정한다.

사건 이후의 신선한 전체 목록에서 이전 UID가 사라지고 동일 namespace/service의 다른 UID에 동일 컨테이너 이름이 있으며 그 Pod가 Running이고 삭제 중이 아니어야 한다. 사건 발생 후 생성된 후보가 정확히 한 개일 때 교체를 판정한다. 새 UID는 다른 노드에 있을 수 있다. 이전 UID가 남은 rollout, 새 UID 없는 축소, 컨테이너 재시작, kubelet CPU 표본 누락은 단독 종료 근거가 아니다. 종료 증거에 이전·새 UID, 수신한 스냅샷 키, inventory 관측 시각과 resource_version을 남긴다.

각 Pod의 `created_at`은 Kubernetes `metadata.creationTimestamp`의 UTC 시각이다. 누락되거나 유효한 UTC 시각으로 읽을 수 없으면 null이다. 이때도 해당 UID는 목록에 남긴다. Collector는 생성 시각이 null이거나 필드가 없는 구버전 후보만으로 교체를 확정하지 않는다.

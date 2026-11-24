# 노드·Pod 리소스 독립 검증

**실행 `resources-live-01` 통과.** 2026-11-24 UTC, 단일 노드 kind에서 노드 1개와 대상 서비스 10개의 Pod 10개를 확인했다. 각 Pod의 UID·이름·서비스·노드가 Kubernetes와 Collector에서 일치했다. 개발팀이 배포한 클러스터에서 검증자는 GET과 로그 조회만 수행했다. [실제 배치](../evidence/experiments/resources-live-01/inventory.json) · [팀 API 계약](../docs/resource-api.md)

## 실제 클러스터 결과

| 확인 항목 | 측정과 근거 |
|---|---|
| 노드별 Agent·Heartbeat | DaemonSet 희망 1, Ready 1. 최신 API를 두 번 조회했을 때 노드는 모두 HEALTHY였고, 유효 Heartbeat 수신 UTC는 14:09:51.543087에서 14:09:56.545859로 진행했다. [최신 API 원문](../evidence/experiments/resources-live-01/latest-observations.json) |
| UID·시계열 | 노드 필터의 반개방 구간 [14:09:36.511044, 14:10:05.725978)에 6개 시점 × 11개 대상 = 66행. 같은 기간 결제 service_id와 pod_uid를 함께 적용하면 6행이었다. 모든 대상에서 RX·TX 속도가 숫자인 구간을 적어도 한 번 확인했다. [필터와 조회 원문](../evidence/experiments/resources-live-01/history.json) |
| 값·단위 | kubelet Summary를 별도로 두 번 읽어 22개 노드·Pod 관측의 CPU(nanocore ÷ 10⁹), working set(B), RX·TX 누적량(B)을 같은 UID의 API 이력과 대조했다. 22개 모두 네 값이 일치했다. [Summary 필드](../evidence/experiments/resources-live-01/kubelet-observations.json) |
| 속도·결측 | Agent의 초기 6회 수집에서 11개 대상 × 2방향 × 6회 = 132개 속도를 원본 카운터와 `network.time`으로 재계산했다. 숫자 38개와 결측 94개가 일치했다. 노드 예로 14:09:04~14:09:14의 RX는 (360500397−360495835)/10 = **456.2 B/s**, TX는 (6350223−6326507)/10 = **2371.6 B/s**였다. 같은 원시 시각을 재관측한 주기는 결측이었다. 수신 성공 3개 스냅샷의 33행도 전송 본문과 API 이력이 일치했다. [Agent 원시·전송값](../evidence/experiments/resources-live-01/agent-source.json) |
| Agent 재기동·E2 호환 | 배포팀의 Agent 교체로 boot_id가 `3e9ca96b…`에서 `8d596c34…`로 바뀌었다. 새 기동 seq 1 Heartbeat가 HTTP 200이었고 이전 기동의 결제 Pod 행을 같은 UID·시각으로 조회했다. Collector 배포 전후 기존 E2 사건 `415adeb0-d292-4a38-81cb-4ae2ef0cc8c8`의 발생·복구 시각과 심각도는 일치했다. `/`와 `/resources`도 HTML을 반환했다. [재기동 후 조회](../evidence/experiments/resources-live-01/post-rollout.json) · [결제 이전](../evidence/experiments/resources-live-01/payment-before.json) · [결제 이후](../evidence/experiments/resources-live-01/payment-after.json) · [화면 진입점](../evidence/experiments/resources-live-01/page-check.json) |

**결제 Pod 실측 예시.** 14:09:36.658 UTC, UID `f5abc3a1-ea44-4421-a242-6863ac5de12d`에서 CPU **0.001476257 core**, 메모리 **69,144,576 B**, 수신 **189,812 B / 221.78 B/s**, 송신 **144,791 B / 164.28 B/s**였다. 같은 UID를 브라우저 시계열에서 선택할 수 있다. [조회 원문](../evidence/experiments/resources-live-01/history.json) · [노드·Pod 화면 기록](../evidence/dashboard/resources-live-01/capture.json)

**기동 시 관측 공백.** 첫 기동의 seq 1~6(Heartbeat 3건·스냅샷 3건)은 새 API가 준비되기 전 HTTP 404를 받았다. 위 132개 속도의 재계산에는 이때 수집한 Agent 로그도 포함된다. Collector 저장 건수에는 수신 성공분만 포함했다. [재시도 로그](../evidence/experiments/resources-live-01/startup-warnings.txt)

## 임시 DB와 합성 입력으로 확인한 경계 조건

계약의 `observed_at`은 API 구간·정렬에, kubelet의 `network.time`은 속도 계산에, 신선한 Heartbeat의 수신 시각은 20초 만료 판정에 사용했다. 독립 수용 테스트 6개에서 다음을 확인했다. [수용 테스트](../experiments/test_resource_contract.py) · [실행 로그](../evidence/experiments/resources-live-01/synthetic-api.txt)

- 같은 키·본문의 재전송은 1건으로 저장되고, 같은 키의 내용 또는 메시지 종류가 다르면 HTTP 409였다. 과거 표본은 이력에 남고 현재 UID를 되돌리지 않았다. 두 노드 필터, Pod 이름을 재사용한 새 UID, UID·서비스·시간 조합 필터와 끝 시각 제외가 통과했다.
- 통계 조회 실패 중에도 Heartbeat를 전송했다. 20초 만료 뒤 API 요청 없이 중앙 타이머가 사건을 열었다. 중복·오래된 기동은 복구 횟수를 늘리지 않았고, 새 기동의 유효한 두 번째 Heartbeat로 닫혔다.
- 첫 관측·새 UID·같은 원시 시각에는 속도가 결측이었다. 한 방향 카운터가 초기화된 경우 다른 방향 속도는 계산됐다. 임시 Collector 앱 재시작 뒤 최신 상태·이력이 유지됐고, 가상 시계를 7일 이후로 이동했을 때 기간 만료 행이 DB에서 삭제됐다.
- 기존 E2 합성 HTTP 시나리오 34단계도 통과했다. 고유 표본 31건, 독립 중단 2회와 같은 ID 복구 1회를 확인했다. [E2 재검증 원문](../evidence/experiments/resources-live-01/synthetic-e2.jsonl)

저장소 루트에서 `python3 -B experiments/verify_resource_capture.py`로 실측 계산을 다시 확인할 수 있다. Collector 테스트 의존성을 설치한 환경에서는 `python -B -m unittest -v experiments.test_resource_contract`로 경계 조건을 재현한다. [실측 검산 코드](../experiments/verify_resource_capture.py)

이번 쇼핑몰 실측은 단일 노드의 짧은 구간이다. Pod UID 교체·카운터 초기화·7일 만료는 합성 입력으로 확인했다. 통합 검증에서는 별도의 2노드 kind 클러스터에서 노드마다 Agent 하나가 배치되고 두 노드의 실제 Heartbeat와 자원 표본이 같은 Collector에서 갱신되는 것을 확인했다. E1 부하와 E5 노드 장애, 다중 VM, 10개 서비스의 개별 가용성 검증은 남아 있다. [두 노드의 실측 기록](../evidence/experiments/resources-multinode-01/observations.json)

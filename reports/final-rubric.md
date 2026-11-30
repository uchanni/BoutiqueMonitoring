# 과제 2 제출용 채점표

**새 환경에서 주문 한 건을 끝까지 확인했다.** 11월 30일, 구현 커밋 `17dcc8c`를 README에 따라 빈 단일 노드 kind에 설치했다. 서비스 10개가 모두 UP이었고, 상품 조회부터 주문 완료까지 HTTP 200과 확인번호를 받았다. 같은 실행에서 frontend의 수신·송신 속도와 주문 후 나타난 결제·배송 두 경로를 화면과 API로 대조했다. [새 설치 보고서](../evidence/experiments/readme-final-02/README.md) · [기본 화면](../evidence/experiments/readme-final-02/ui/overview.png) · [주문 영수증](../evidence/experiments/readme-final-02/order.json)

대상은 Google Online Boutique의 기존 앱 서비스 10개다. 앱 소스 수정 없이 Kubernetes에 배포하고, 수집기·저장 및 조회 API·탐지 규칙·대시보드를 직접 구현했다. 노드 중지 실험은 서버 1대와 워커 2대의 별도 VM 환경에서 수행했다. 아래 점수는 과제 §6·§8의 배점이다. [시스템 구성도](../docs/e5-architecture.png) · [구현 원리](../docs/architecture.md)

## 기본 평가 · 125점

| 평가 항목 | 검증한 동작과 결과 | 해석할 때의 한계 | 대표 화면 · 원자료 |
|---|---|---|---|
| **Agent와 메트릭 수집 · 25점** | 세 VM에서 생존 신호와 노드·Pod의 CPU, 메모리, 네트워크 사용량을 수집했다. 같은 길이의 5분 실험에서 Pod 수신·송신 속도의 결측이 각각 398/600행에서 **4/600행**으로 줄었다. | 보완 후 600행 중 새 측정은 196행, 직전 구간 재표시는 400행이다. | [리소스 화면](../evidence/experiments/network-interval-e5-01/resources.png) · [kubelet 원표본](../evidence/experiments/network-interval-e5-01/after-kubelet-direct.jsonl) · [서비스별 검산](../evidence/experiments/network-interval-e5-01/verification.md) |
| **Collector와 데이터 관리 · 20점** | E5에서 Collector를 교체한 뒤 같은 사건 ID로 다시 조회했다. 가용성 사건 **29건**과 기존 표본 **379,576건**의 값이 보존됐다. | 7일 넘게 열린 사건의 보존 경계는 시계를 앞당긴 SQLite 시험으로 확인했다. | [사건 상세](../evidence/experiments/collector-retention-upgrade-live-01/dashboard/after/detail.png) · [DB 전후 대조](../evidence/experiments/collector-retention-upgrade-live-01/sqlite-comparison.json) · [7일 경계 시험](../evidence/experiments/service-retention-synthetic-01/README.md) |
| **서비스 상태와 통신 성능 · 20점** | 새 설치에서 10개 서비스가 모두 UP이었다. 체크아웃→결제·배송 연결은 각각 **25/25회 성공**했고, 연결 시간 p95는 결제 2.27 ms, 배송 2.15 ms였다. | p95는 새 TCP 연결에 걸린 시간이다. 주문 완료는 별도 영수증으로 확인했다. | [두 경로 화면](../evidence/experiments/readme-final-02/ui/topology.png) · [소켓·연결 점검 표본](../evidence/experiments/readme-final-02/observations.json) |
| **장애 탐지 엔진 · 25점** | 결제를 중단하자 연속 실패 3회에 사건이 열렸다. 복구 후 연속 성공 2회에 **같은 사건 ID**가 닫혔다. 나머지 네 유형의 결과는 아래 실험표에 있다. | 초기 버전은 결제 중단 1회를 놓쳤다. 요청을 받을 결제 인스턴스가 0개일 때의 처리 방식을 고쳐 재실험했다. | [기본 화면의 복구 사건](../evidence/dashboard/payment-incident-live-01/recovered.png) · [같은 실행의 사건·표본](../evidence/dashboard/payment-incident-live-01/collector-check.json) |
| **기본 대시보드 · 10점** | 1440×900 한 화면에서 서비스 10개의 상태, 최근 15분 추이, 현재 장애와 최근 복구를 확인했다. 결제 중단 시 화면에 발생 시각과 판정 근거가 함께 표시됐다. | E5의 UNKNOWN 배지 겹침을 수정한 뒤에는 당시 응답을 재생해 배치를 확인했다. | [결제 중단 화면](../evidence/dashboard/payment-incident-live-01/down.png) · [화면과 API 응답](../evidence/dashboard/payment-incident-live-01/capture.json) · [E5 화면 재생](../evidence/dashboard/e5-overview-layout-replay-01/README.md) |
| **기능 검증과 결과 분석 · 25점** | E1–E5에서 주입·탐지·해제·복구 시각을 기록했다. 별도 정상 대조에서는 E5에 30분간 상품 조회를 보내 **180/180회 성공**, 대응 가능한 화면 **179/179회 일치**를 확인했다. | 첫 요청은 첫 화면 수집 전에 끝났다. 이 30분 동안 외부 상품 조회 실패는 없었다. | [30분 실측 그래프](../evidence/experiments/retention-product-30m-live-02/timeline.png) · [요청별 응답](../evidence/experiments/retention-product-30m-live-02/probes.jsonl) · [화면 기록](../evidence/experiments/retention-product-30m-live-02/ui/frames.jsonl) |

과부하 중 frontend Pod를 교체하는 경우도 시험했다. 이전 경고는 현재 장애 목록에서 사라졌고, 같은 ID의 이력에 종료 시각과 ‘Pod 교체로 종료’가 남았다. [교체 후 화면](../evidence/experiments/cpu-pod-replacement-live-01/screen/recovered.png) · [종료 시점의 Pod 목록](../evidence/experiments/cpu-pod-replacement-live-01/inventory-at-closure.json)

## 필수 장애 실험 · E1–E5

탐지 시간은 장애 주입 확인부터 사건이 열릴 때까지, 복구 시간은 장애 해제 확인부터 같은 사건이 닫힐 때까지다. 표의 화면과 기록은 각 행에서 같은 실행을 가리킨다. 정확한 네 시각, 사건 ID, 정상 대조 시간과 오탐·미탐 횟수는 상세 보고서에 있다. [장애 실험 보고서](experiments.md)

| 주입한 장애 | 실제 결과 | 탐지 / 복구 | 대표 화면 · 원자료 |
|---|---|---|---|
| **E1 · frontend에 CPU 부하** | CPU 한도 대비 최고 99.54%로 경고가 열렸다. 같은 시간 결제는 최고 0.41%였고, 부하 해제 후 경고가 닫혔다. | 47.3초 / 31.8초 | [과부하 화면](../evidence/dashboard/e1-live-01/warn.png) · [컨테이너 CPU 이력](../evidence/experiments/e1-live-01/cpu-history.json) |
| **E2 · 결제 서비스 중단** | 결제 복제 수를 1→0→1로 바꾸자 DOWN을 거쳐 복구됐다. 첫 성공 주문은 사건이 닫힌 뒤 약 96초 후였다. | 19.1초 / 19.2초 | [중단 화면](../evidence/dashboard/e2-payment-live-02/down.png) · [수정 후 표본](../evidence/experiments/e2-payment-live-02/collector-rows.json) · [수정 전 미탐](../evidence/experiments/e2-payment-live-01/result.json) |
| **E3 · 체크아웃→결제에 350 ms 지연** | 대상 경로에 지연 경고가 열렸다. 독립 경로는 3/3회 성공했고, 지연 중에도 주문은 완료됐다. | 11.4초 / 5.6초 | [지연 화면](../evidence/dashboard/e3-live-01/warn.png) · [두 경로의 이력](../evidence/experiments/e3-live-01/history.json) |
| **E4 · 체크아웃→결제만 차단** | 대상 경로 5/5회가 시간 초과였다. 다른 출발지에서 결제로 보낸 5회는 모두 성공했다. | 13.3초 / 7.5초 | [차단 화면](../evidence/dashboard/e4-live-01/failed.png) · [두 경로의 이력](../evidence/experiments/e4-live-01/history.json) |
| **E5 · 결제 워커 VM 중지** | 워커를 ‘단절 의심’으로 표시했고 다른 두 VM은 계속 보고했다. 워커 복귀 후 생존 신호 2회로 사건이 닫혔다. 첫 성공 주문은 VM이 다시 실행된 것을 확인한 뒤 약 909초 후였다. | 13.8초 / 15.5초 | [단절 화면](../evidence/dashboard/e5-live-01/suspected.png) · [생존 신호](../evidence/experiments/e5-live-01/heartbeats.json) · [주문 시도](../evidence/experiments/e5-live-01/order-attempts.jsonl) |

E5의 13.8초는 VM **중지 확인** 기준이다. 탐지 규칙의 기준인 **마지막 생존 신호 수신**부터는 약 21초가 걸렸다. 최초 240초에는 주문 복구를 확인하지 못해 관측을 연장했고, 연장 중 약 22초의 조회 공백이 있었다. [원 실험 타임라인](../evidence/experiments/e5-live-01/timeline.jsonl) · [연장 관측의 주문 영수증](../evidence/experiments/e5-live-01/extended-order.json)

## 보너스 · 최대 75점

| 단계 | 검증한 동작과 결과 | 관측 범위 | 대표 화면 · 원자료 |
|---|---|---|---|
| **L1 · 통신 방향 표시 (+20)** | 수동 주문 전후 서비스 10개 사이의 방향선이 **0→14개**로 늘었다. 양쪽 Pod 주소와 실제 송수신 바이트를 대조했다. | 소켓에서 데이터 변화를 관측한 횟수다. 한 연결에서 여러 요청이 오갈 수 있다. | [주문 후 지도](../evidence/bonus/l1-live-01/after.png) · [주문과 소켓 표본](../evidence/bonus/l1-live-01/capture.json) |
| **L2 · 경로별 지연·실패 표시 (+25)** | 배송에만 지연을 주자 p95 352.69 ms로 경고가 떴다. 배송 차단 화면에서 배송은 시간 초과 **3/43**, 같은 시점 결제는 정상 **0/64**였다. | 품질을 측정한 방향은 체크아웃→결제·배송 두 개다. 횟수는 직전 5분 기준이다. | [지연 화면](../evidence/bonus/l2-multiroute-live-01/delay.png) · [차단 화면](../evidence/bonus/l2-multiroute-live-01/blocked.png) · [차단 시점 원자료](../evidence/bonus/l2-multiroute-live-01/blocked.json) |
| **L3 · 실제 통신으로 자동 발견 (+30)** | 미등록 서비스가 frontend를 호출하자 지도에 등장했다. 호출을 멈춘 뒤 마지막 관측에서 정확히 **300초**가 지나자 방향선과 호출자가 사라졌다. 호출자 Pod는 계속 실행 중이었다. | 쇼핑몰 네임스페이스 안에서 수신 관측기가 설치된 서비스로 들어오는 연결을 확인했다. | [호출 중](../evidence/bonus/l3-live-01/active.png) · [만료 후](../evidence/bonus/l3-live-01/expired.png) · [만료 경계 응답](../evidence/bonus/l3-live-01/boundary.json) |

## 제출물과 재현 방법

[전체 소스](../src/) · [Kubernetes 배포 파일](../deploy/) · [README](../README.md) · [아키텍처와 수집·탐지 알고리즘](../docs/architecture.md) · [기본 화면 시연](../evidence/dashboard/) · [장애 실험·결과 분석](experiments.md) · [보너스 증빙](../evidence/bonus/) · [실험별 재현·검산 명령](../experiments/README.md)

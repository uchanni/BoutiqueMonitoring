# 과제 2 최종 제출 증빙 감사

**판정** · 커밋 `776b447`에는 §6 기본 6개 항목과 §10 E1–E5의 실환경 증빙이 있다. §8 L1과 L3는 실제 주문·호출로 재검산했고, L2는 체크아웃에서 결제·배송으로 향하는 **두 경로**에서 실증했다. 후속 실험에서 과부하 중인 frontend Pod를 교체해 같은 CPU 사건이 종료 이력으로 옮겨지는 것도 확인했다. 장기 가용성 장애의 원표본 보존은 합성 시계와 실제 SQLite로 검증했다. 표의 점수는 과제 원문의 배점이며 실제 부여 점수는 평가자가 결정한다.

기준 원문은 `assignment2.pdf` 2쪽 §6, 3쪽 §§8·10·11이다. SHA-256은 `4caabfcb95ffef713a2d5aff6f9a1b78c02107f80ee059b55e55b736b4bfd746`이다. 2026-11-30 KST에 원문의 요구사항과 저장된 증거를 독립 대조했다. 아래 사건 시각은 UTC다. 실행 당시 버전과 촬영 시점은 각 원자료를 따른다.

## §6 기본 125점

| 항목 | 배점 | 확인한 증거와 범위 |
|---|---:|---|
| Agent와 메트릭 | 25 | 단일 노드의 10개 Pod UID, 이력 66행, kubelet 직접 일치 22건. 네트워크 속도 132개 중 수치 38개·결측 94개를 재계산했다. E5에서 서로 다른 세 노드의 Heartbeat와 배치를 확인했다. 초기 설치 시 404로 저장되지 않은 6회 전송도 기록돼 있다. 후속 E5 동등 5분 창에서 Pod 방향별 속도 결측이 398/600행에서 4/600행으로 줄었고, 새 실측 196행과 재표시 400행을 원표본으로 구별했다. [E5 속도 검산](../evidence/experiments/network-interval-e5-01/README.md) [자원 검증](resources.md) · [다중 노드 원자료](../evidence/experiments/resources-multinode-01/observations.json) |
| Collector와 데이터 관리 | 20 | 원본 POST, 시각·노드·서비스·Pod UID별 이력, 서버 재기동 전후의 객체 보존과 중복 억제를 확인했다. 식별키는 Agent·boot·seq다. 결제 외 9개 가용성 사건에서 8일 전 발생 근거 27건이 유지됐다. 복구·재시작 뒤 같은 9개 ID에서 발생·복구 표본 45건을 HTTP로 재조회했다. [보존 경계 검증](../evidence/experiments/service-retention-synthetic-01/README.md) · [이전 DB 업그레이드 결과](../evidence/experiments/service-retention-synthetic-01/upgrade-http.json) |
| 서비스 상태·통신 성능 | 20 | 10개 서비스의 지정 관측원 상태·표본을 두 스냅샷에서 대조했다. E4에서는 체크아웃만 Timeout 5/5이고 독립 경로는 성공 5/5였다. HTTP/TCP 가용성, 새 TCP 연결의 p95·오류율과 실제 상품·주문 성공은 각각 별도 관측이다. [10서비스 원자료](../evidence/experiments/service-summary-live-01/README.md) · [배송·결제 두 경로](../evidence/bonus/l2-multiroute-live-01/README.md) |
| 장애 탐지 | 25 | 다섯 유형에서 판정 규칙·근거 표본·중복 억제·같은 사건 복구를 확인했다. E1의 같은 Pod CPU 정상 복구와 후속 실험의 Pod 교체 종료를 별도로 확인했다. 교체된 UID의 사건은 현재 목록에서 빠졌고 동일 ID와 종료 사유·시각이 최근 이력에 남았다. [E1 실험](experiments.md) · [교체 전후 실측](../evidence/experiments/cpu-pod-replacement-live-01/README.md) |
| 기본 한 화면 | 10 | 1440×900에서 서비스 10개, 4상태 집계·추이·열린 사건·최근 복구를 확인했다. E5 실측 당시 노드 경고는 상세 목록에서 보였고 UNKNOWN 배지가 겹쳤다. 수정본은 같은 네 장면의 저장 응답 재생에서 배지와 근거 간격 12.94px, 두 사건 패널 표시를 확인했다. [기본 화면](../evidence/dashboard/overview-live-01/overview.png) · [실제 노드 사건](../evidence/dashboard/node-stop-overview-live-01/) · [수정 후 재생](../evidence/dashboard/e5-overview-layout-replay-01/README.md) |
| 기능 검증·결과 분석 | 25 | 아래 표에 각 실험의 대조, 주입·탐지·원복·복구와 미탐을 분리했다. cartservice 256Mi 보완 후 실제 주문은 12분간 25/25건 성공했다. E5 보존 정책 배포본에서 별도로 상품을 30분 조회해 180/180회 성공, 대응 가능한 화면 179/179회 일치, 가용성 슬롯 누락 0/3,600건과 Heartbeat 20초 이상 공백 0건을 확인했다. [기존 30분](../evidence/experiments/normal-30m-live-01/README.md) · [상품 카드 30분](../evidence/experiments/product-30m-live-01/README.md) · [보완 후 주문](../evidence/experiments/cart-recovery-live-01/README.md) · [보존 정책 배포본 30분 검증과 결측](../evidence/experiments/retention-product-30m-live-02/README.md) |

## §10 다섯 장애의 원복과 판정

T1은 주입 확인, T2는 최초 사건 개방, T3는 해제 확인, T4는 동일 사건 종료다. 아래는 원 실험의 시각을 밀리초로 반올림한 값이다. 호스트와 Collector 사이의 차이에는 시계 오차가 포함될 수 있다. 별도 기본 화면 녹화는 해당 실행의 화면과 사건 ID를 사용한다.

| 실험·기대 | T1 → T2 / T3 → T4 | 탐지 / 복구 지연 | 원복·대조·미탐 |
|---|---|---|---|
| [E1 frontend CPU](../evidence/experiments/e1-live-01/) · limit 80% 이상 3회 WARN, 70% 미만 2회 복구 | 17:50:56.582 → 17:51:43.839 / 17:51:47.076 → 17:52:18.834 | 47.257 / 31.758초 | 정적 요청 종료, payment 대조 정상. 정상 관측 27.849초 오탐 0, 미탐 0/1. 별도 기본화면 01은 3회 임계값 미충족, 02는 호스트 기준 WARN·복구 표시까지 59.673 / 34.697초. [화면 02](../evidence/dashboard/cpu-overview-live-02/) |
| [E2 결제 01](../evidence/experiments/e2-payment-live-01/) · 복제 1→0→1, DOWN 기대 | 13:54:17.341 → 미탐 / 13:55:18.059 → 해당 사건 없음 | 산출 불가 | 정상 22.339초 오탐 0, 미탐 1/1. 주입 창 첫 표본은 Ready 0·성공, 이후 11개는 Ready 결측·오류. UNKNOWN 지속, 원복 후 주문 성공. 장애 중 화면은 저장 응답 재생이다. |
| [E2 결제 02](../evidence/experiments/e2-payment-live-02/) · Ready 0·실패 3회, Ready 양수·성공 2회 | 13:56:30.913 → 13:56:50.026 / 13:56:55.790 → 13:57:15.021 | 19.114 / 19.232초 | 빈 EndpointSlice 처리 수정 후 122–124번으로 개방, 128–129번으로 같은 ID 복구. 복제 수 1 복원. 정상 0.913초 오탐 0, 미탐 0/1. 첫 성공 주문은 T4+95.921초. [별도 기본 화면 실측](../evidence/dashboard/payment-incident-live-01/) |
| [E3 체크아웃→결제 지연](../evidence/experiments/e3-live-01/) · 성공 연결 250ms 초과 3회 | 05:05:38.941 → 05:05:50.361 / 05:05:54.463 → 05:06:00.031 | 11.419 / 5.568초 | 350ms 지연 해제, 원래 큐 복원, 250ms 이하 2회. 대조 3/3 성공, 주입 중 실제 주문도 성공. 정상 31.857초 오탐 0, 미탐 0/1. [기본 화면](../evidence/dashboard/path-delay-overview-live-01/) |
| [E4 체크아웃→결제 차단](../evidence/experiments/e4-live-01/) · Timeout/오류 3회 CRITICAL | 07:55:52.745 → 07:56:06.010 / 07:56:17.480 → 07:56:25.007 | 13.265 / 7.527초 | 원래 큐 복원·재조회, 같은 ID로 복구, 주문 재개. 주입 중 실제 checkout은 클라이언트 20초 Timeout. 독립 결제 경로는 정상. 정상 31.783초 오탐 0, 미탐 0/1. [기본 화면](../evidence/dashboard/path-failure-overview-live-01/) |
| [E5 실제 워커 VM 중지](../evidence/experiments/e5-live-01/) · Heartbeat 20초 만료 SUSPECTED | 14:44:37.237 → 14:44:51.037 / 14:45:20.972 → 14:45:36.467 | 13.800 / 15.495초 | 같은 VM Running, 새 Heartbeat 104·107로 복구. 결제 Pod는 같은 노드로 돌아왔고, 다른 두 노드와 Collector는 계속 관측됐다. 정상 30.329초 오탐 0, 미탐 0/1. 최초 240초 주문 복구 미확인, 연장 중 22.406초 조회 공백. 첫 성공은 15:00:30.026(T3+909.054초). [기본 화면·서비스 영향](../evidence/dashboard/node-stop-overview-live-01/) |

**분모의 한계** · 각 장애의 대상·규칙·버전·대조 시간은 다르다. 수정 전 E2 미탐과 CPU 연속 조건 미충족 실행을 구분했다. 정상 구간의 관측 오탐 0건만으로 장기 오탐률이나 전체 클러스터의 무장애를 추정할 수 없다. E5 중 결제 경로·서비스 파급과 cart 컨테이너 OOM은 개별 사건이며, SUSPECTED는 원인 추정과 구분한다. [상세 사건 ID·파급·원복](experiments.md)

## §8 보너스 누적 75점

| 단계 | 배점 | 실증과 적용 범위 |
|---|---:|---|
| L1 방향 그래프 | +20 | 정상 주문 전후 서비스 10개, 방향선 0→14, 양방향 데이터 소켓 표본 0→26. Pod 목록의 양쪽 IP·UID, 화면 해시 및 방향별 건수를 다시 대조했다. 소켓 관측 횟수는 RPC 호출 횟수와 다르다. [주문·원자료·화면](../evidence/bonus/l1-live-01/README.md) |
| L2 품질·장애 표시 | +25 | 결제 경로 지연·차단, 이후 한 화면에서 결제·배송 둘을 비교했다. 배송 WARN p95 352.69ms, FAILED Timeout 3/43일 때 결제는 NORMAL·0/64. 두 사건 모두 동일 ID로 복구. 앱 소켓으로 확인한 경로에 능동 TCP 연결 지연을 표시하며 나머지 앱 경로의 품질은 미측정이다. [결제](../evidence/bonus/l2-live-01/README.md) · [두 목적지](../evidence/bonus/l2-multiroute-live-01/README.md) |
| L3 트래픽 기반 발견 | +30 | 미등록 호출자가 CSS GET 25회 성공. 같은 탭의 노드 10→11→10, 마지막 양방향 표본+299.999999초에서 관계 유지, +300초에서 만료. 이때 호출자 Pod와 Service는 모두 존재했다. 단일 boutique 네임스페이스의 Running Pod 식별·계측된 수신 측 범위이며, 기본 가용성 분모는 10개다. [경계 양쪽의 API와 화면](../evidence/bonus/l3-live-01/README.md) |

## §11 제출물 점검

[전체 소스](../src/)와 [실험·검산 도구](../experiments/), [Kubernetes 배포 파일](../deploy/), [설치·종료 README](../README.md), [아키텍처·수집·탐지 알고리즘](../docs/architecture.md), [기본 화면](../evidence/dashboard/), [장애 결과 분석](experiments.md), [보너스 증빙](../evidence/bonus/)이 있다. 필수 제출물 종류의 누락은 발견하지 않았다. 깨끗한 소스에서 설치 당시 성공한 [기존 README 재현](../evidence/experiments/readme-clean-01/README.md)은 880a76b 기준이다. 776b447의 새 kind에서는 정상 주문, 서비스 10개와 토폴로지 14개 방향선 및 두 경로의 품질 표시를 실측했다. [당시 설치 결과](../evidence/experiments/readme-final-01/README.md)

네트워크 속도 보완 후 커밋 `17dcc8c`를 빈 kind에 다시 설치했다. 기본 화면의 서비스 10개 UP, 주문 확인번호, frontend의 RX·TX 측정 구간, 주문 후 체크아웃→결제·배송 두 방향선을 실제 화면과 API로 대조했다. [새 설치 결과와 화면 세 장](../evidence/experiments/readme-final-02/README.md)

## 오프라인 검산 실행 기록

아래 명령은 저장소 루트에서 실행한다. `verify_NAME`은 `python3 -B experiments/verify_NAME.py <기록 폴더>`를 의미한다. 당시 기록을 대상으로 원자료·화면 검산 21개와 보조 검산을 실행했다.

| 검사 | 입력 및 결과 |
|---|---|
| 원 E1/E3/E4/E5 | `verify_e1/e3/e4/e5` 각각 evidence/experiments의 해당 live-01, 모두 종료 0. E5 `--first-window`만 추가한 별도 실행은 종료 1로 초기 창의 주문 실패 재현 |
| 기본 화면 5종 | `verify_cpu_overview`(02), `verify_payment_incident`, `verify_path_delay_overview`(delay·failure 각각), `verify_node_stop_overview` 모두 종료 0 |
| 보너스 | `node experiments/capture_topology_quality.cjs --verify` E3·E4 각각, `verify_multiroute`, `verify_discovery` 모두 종료 0. 전용 replay CLI가 없는 L1은 capture.json의 양방향 bytes, IP·UID·방향별 집계, 주문 영수증·PNG SHA-256을 별도 재계산했다. 원 E2 두 실행도 collector-rows·timeline·down-state를 직접 대조했다. |
| 자원·서비스·장기 관측 | `verify_resource_capture`(고정 입력), `verify_service_summary`(최초·final), `verify_trend_samples`, `analyze_normal_window.py --verify`, `verify_product_window.py --verify`, `verify_cart_recovery` 모두 종료 0. 추가로 `deploy/node-agent/verify-capture.py`에서 12개 수신 POST, 저장 66행 일치 |
| 화면 재생·합성 | `verify_overview.cjs`, `verify_service_trends.cjs`, `verify_incidents.cjs`의 `--synthetic` 통과. `replay_e5_overview_layout.cjs --out <새 경로>`로 E5 저장 응답 네 장면 재생 통과. 이 검사는 새 실환경 장애 횟수에 포함하지 않았다. |

임시 SQLite를 사용한 E2 수용 시험은 고유 표본 31개·합성 중단 2회·복구 1회로 통과했다. Agent 35개, Collector 65개, 독립 계약·분석 19개로 단위·통합 테스트 119개가 통과했다. 당시 커밋의 새 임시 DB에서 [중앙 저장 반례 재현기](../evidence/experiments/readme-final-01/reproduce_collector_review.py)도 실행해 CPU 사건 잔존과 장기 가용성 근거 소실을 확인했다.


**CPU 사건 후속 검증** · 단일 노드 kind의 frontend가 CPU 한도 대비 99.099%, 99.326%, 99.515%를 기록해 18:24:42.914 UTC에 사건 `a47582d7-e27f-458d-b7e5-472fdab23bf8`이 열렸다. 새 Pod가 Ready가 되고 이전 UID가 사라진 뒤 18:25:02.916 UTC에 같은 사건이 `pod_replaced`로 종료됐다. 화면에 현재 장애 0건과 두 UID가 표시됐다. 다른 노드로의 교체, 기존 DB 업그레이드, 오래된 표본 재전송은 합성 입력으로 대조했다. 수정 후 Agent 36개, Collector 68개, 독립 계약·분석 19개 테스트가 통과했다. [실험과 대조군](../evidence/experiments/cpu-pod-replacement-live-01/README.md) · [종료 화면](../evidence/experiments/cpu-pod-replacement-live-01/screen/recovered.png)

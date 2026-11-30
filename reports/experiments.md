# 장애 실험 결과

## E1 · frontend 컨테이너 CPU 과부하

**e1-live-01 합격.** 2026-11-25 02:50~02:53 KST, 단일 노드 kind에서 정상 주문을 마친 뒤 frontend의 기존 CSS 한 파일에만 요청을 보냈다. `frontend/server`가 기존 CPU limit 200m 대비 최고 **99.54%**를 기록했고, 같은 시간 대조군 `paymentservice/server`의 최고치는 **0.41%**였다. 앱 이미지와 리소스 제한은 실험 내내 유지했다. 아래 시각은 2026-11-24 UTC다. [사전 기준](../evidence/experiments/e1-live-01/criteria.md) · [배포·limit](../evidence/experiments/e1-live-01/deployment.json) · [정상 주문](../evidence/experiments/e1-live-01/normal-order.json)

| 실행 ID | 정상 대조 | T1 요청 시작 | T2 최초 WARN | T3 요청 종료 | T4 사건 복구 | 탐지 / 복구 지연 | 기대 사건·실제 사건 ID | 예상 밖 사건·오탐 | 미탐 / 유효 주입 |
|---|---|---|---|---|---|---|---|---|---|
| e1-live-01 | 정상 주문 1건, 대상·대조 정상 | 17:50:56.582134 | 17:51:43.839271 | 17:51:47.075791 | 17:52:18.833851 | 47.257137초 / 31.758060초 | frontend/server · cpu-overload-v1 · 3d876315-5183-4ba0-b1e9-63fcc9bd3a93 | 없음 · 0건 | 0/1 |

팀 설정은 **limit 대비 80% 이상인 서로 다른 CPU 관측 3회에 개방, 70% 미만 2회에 같은 사건 복구**다. 사건에 연결된 행을 동일 Pod UID·컨테이너 기동 시각의 이력에서 찾아 연속성을 확인하고, `100 × cpu_cores / 0.200`으로 다시 계산했다. 5초마다 같은 kubelet 시각을 재수신한 행은 새 표가 되지 않았다. [전체 10개 서비스 CPU 이력](../evidence/experiments/e1-live-01/cpu-history.json) · [독립 kubelet 관측](../evidence/experiments/e1-live-01/kubelet.jsonl) · [검산 결과](../evidence/experiments/e1-live-01/independent-check.json)

| 근거 | 표본 ID | kubelet CPU 시각 | CPU (core) | limit 대비 |
|---|---:|---|---:|---:|
| 개방 1/3 | 286 | 17:51:13 | 0.199074457 | 99.5372% |
| 개방 2/3 | 316 | 17:51:26 | 0.198973376 | 99.4867% |
| 개방 3/3 | 346 | 17:51:43 | 0.198183776 | 99.0919% |
| 복구 1/2 | 386 | 17:52:00 | 0.041530107 | 20.7651% |
| 복구 2/2 | 416 | 17:52:18 | 0.000200964 | 0.1005% |

**트래픽과 대조.** 사전 점검 때 장바구니 연결 거부가 한 번 있었고, 장바구니 재기동 후 사전 주문과 본 실행의 정상 주문이 각각 완료됐다. 본 실행의 주문 ID는 `87485847-e82f-11f1-a7be-4a24295767a1`이다. 정적 CSS 조회에는 주문이 포함되지 않는다. 벤치마크는 50.465초에 GET **68,487건 완료, 실패 0건**을 기록했다. 동시 요청 8개는 벤치마크 기준이며 실험기가 HTTP 상태를 점검하는 GET을 한 번씩 별도로 보냈다. 전체 frontend 연결 상한은 9개다. WARN 캡처 직후 실험기가 벤치마크에 SIGINT를 보내 종료했다. T1~T3의 호스트 경과는 50.493657초다. [HTTP 실행 기록](../evidence/experiments/e1-live-01/http-benchmark.log) · [타임라인](../evidence/experiments/e1-live-01/timeline.jsonl)

**오탐·미탐.** 정상 대조 경과 30.943739초 동안 frontend의 신규 오탐은 0건이었다. 직전 조회 상태를 다음 조회까지 적용하면 NORMAL로 관측된 시간은 27.849321초(0.00773592시간)다. 최초 조회 전과 UNKNOWN 1회 구간을 제외한 분모이므로 관측 오탐률은 **0건 / 0.00773592시간**이다. 주입 중 기대 사건 1건, 중복 0건, 미탐 0/1이었다. 전체 DB 조회에서 다른 CPU·결제·Heartbeat 신규 사건은 0건이었다. 실험 구간에 최신 발생 시각이 속하는 boutique·monitoring의 Kubernetes Warning도 0건이었다. 단일 실행이라 장기간 탐지 성능을 추정하기에는 관측 시간이 짧다. [상태 추이](../evidence/experiments/e1-live-01/states.jsonl) · [예상 밖 사건 조사](../evidence/experiments/e1-live-01/unexpected-events.json)

**화면과 관측 공백.** 정상 화면에는 frontend CPU NORMAL이, WARN·복구 화면에는 같은 사건 ID와 각각의 근거 표본 ID가 표시됐다. T3 이후 17:51:57경 로컬 Collector 포트포워드 연결이 끊겨 실시간 화면·독립 kubelet 폴링에 공백이 생겼다. Collector Pod의 재시작 횟수는 0이었고, 저장 이력에서 복구 두 표와 실제 T4를 확인했다. 같은 서비스에 읽기 전용으로 다시 연결해 17:52:39.651에 복구 화면을 캡처했다. 사후 1회 시계 비교에서 Collector−호스트 오프셋 범위는 −7.7~+91.8ms였다. [정상 화면](../evidence/dashboard/e1-live-01/normal.png) · [WARN 화면](../evidence/dashboard/e1-live-01/warn.png) · [복구 화면](../evidence/dashboard/e1-live-01/recovered.png) · [연결 종료 로그](../evidence/experiments/e1-live-01/port-forward-error.log) · [Collector 상태](../evidence/experiments/e1-live-01/collector-after.json)

### E1 재현과 검산

저장소 루트에서 실행한다. 전용 로컬 kind에 E1 Agent·Collector·UI를 배포하고, 정상 주문이 가능한지 확인한다. 실행 환경에는 kubectl, Python 3.11+, ApacheBench(`ab`), Node 20+, Playwright와 Chrome이 필요하다. `KUBECONFIG`에는 전용 kubeconfig 경로를, `E1_CONTEXT`에는 그 파일의 kind context 이름을 설정한다. 아래 첫 명령은 클러스터 연결·CPU·정적 경로를 점검한다. 두 번째 명령은 새 실행 ID로 주문, 정상 대조, 요청, 캡처, 원복 관측까지 수행한다. 두 포트는 스크립트가 loopback에 열고 종료 때 정리한다. 동일 ID의 실행 기록은 보호한다. [실행 스크립트](../experiments/run_e1.py) · [독립 검산 스크립트](../experiments/verify_e1.py)

```sh
python3 -B experiments/run_e1.py e1-live-02 --kubeconfig "$KUBECONFIG" --context "$E1_CONTEXT" --frontend-port 12791 --collector-port 12792 --check-only
python3 -B experiments/run_e1.py e1-live-02 --kubeconfig "$KUBECONFIG" --context "$E1_CONTEXT" --frontend-port 12791 --collector-port 12792
python3 -B experiments/verify_e1.py evidence/experiments/e1-live-02
```

기존 실행 검산은 `python3 -B experiments/verify_e1.py evidence/experiments/e1-live-01`로 수행한다. 이 명령은 저장된 자료만 읽는다. 포트는 `E1_FRONTEND_PORT`, `E1_COLLECTOR_PORT`로도 정할 수 있다. 제출용 스크립트는 읽기 API를 Kubernetes 서비스 프록시로 조회하고 화면 포트포워드가 종료되면 다시 연결한다. 이번 실험의 준비 신호는 실행 01에만 적용했다.

### 기본 대시보드에서 frontend CPU 과부하와 복구 확인

2026-11-26 전용 3노드 Kubernetes 클러스터에서 frontend의 정적 CSS 파일에 동시 GET 8개로 부하를 주었다. 기본 대시보드에서 frontend 추이를 선택한 뒤 같은 탭의 자동 갱신으로 아래 세 장면을 촬영했다. 각 장면에서 서비스 10개와 추이 차트 4개, 현재 장애와 최근 복구 패널을 1440×900 화면에서 확인했다.

| 기본 화면 | 상태별 개수 | 화면에 표시된 판정 근거 |
|---|---|---|
| [정상](../evidence/dashboard/cpu-overview-live-02/normal.png) | UP 10 | frontend Ready 1개, HTTP 점검 성공. 같은 시점의 CPU 상태 API는 CPU 한도 0.2코어 대비 0.357%를 기록했다. |
| [과부하](../evidence/dashboard/cpu-overview-live-02/warn.png) | UP 9 · WARN 1 | frontend 행에 CPU 과부하. 현재 장애 카드에 한도 대비 **99.063%, 99.027%, 99.108%**로 **80% 이상 3회 연속**을 표시했다. HTTP 가용성 점검은 성공했다. |
| [복구](../evidence/dashboard/cpu-overview-live-02/recovered.png) | UP 10 | 현재 장애 0건. 최근 복구 카드에 **21.753%, 0.277%**로 **70% 미만 2회 연속**을 표시했다. |

사건 ID는 `02a68a15-3276-4a6b-be54-3237b9314036`이다. Collector는 07:38:28.176 UTC에 사건을 열고 07:39:03.179 UTC에 닫았다. 같은 Pod·컨테이너 기동의 발생 표본 118158·118188·118218과 복구 표본 118248·118288에 대해 각각 `100 × 사용 코어 / 0.2`를 계산해 카드의 수치와 대조했다. 브라우저와 부하 발생기의 공통 호스트 시계로 측정한 **부하 시작부터 WARN 화면까지는 59.67초, 부하 종료부터 복구 화면까지는 34.70초**였다. CPU 추이 그래프는 최근 15분간의 1분 단위 집계이므로 복구 직후에도 부하 구간이 보인다. [화면별 API 응답](../evidence/dashboard/cpu-overview-live-02/capture.json) · [CPU 원표본](../evidence/dashboard/cpu-overview-live-02/cpu-history.json) · [독립 검산](../evidence/dashboard/cpu-overview-live-02/independent-check.json)

첫 실행에서는 75,000건 요청 상한에 약 32초 만에 도달했다. frontend가 99.10%에 도달한 다음 표본은 79.45%여서 3회 연속 조건을 충족하지 않았다. 두 번째 실행에서는 동시 요청 수를 유지하고 시간 상한을 95초, 요청 수 상한을 200,000건으로 설정했다. WARN 화면을 저장한 직후 부하를 종료했고, 벤치마크는 149,922건 완료와 실패 0건을 기록했다. 정상부터 WARN까지 결제 대조군의 서로 다른 CPU 표본 4개의 최댓값은 한도 대비 0.552%였다. 이 두 실행에서 3회 연속 조건을 충족한 주입은 1회였고 해당 CPU 사건이 한 번 열렸다. [첫 실행 종료 후 표본](../evidence/dashboard/cpu-overview-live-01/after-load-history.json) · [두 번째 실행 기록](../evidence/dashboard/cpu-overview-live-02/timeline.json) · [벤치마크](../evidence/dashboard/cpu-overview-live-02/benchmark.log)

## E2 · 결제 서비스 중단

2026-11-24 UTC, 단일 노드 kind 클러스터 `kind-boutique-e2-rdvsny`, Online Boutique v0.10.7. 두 실행 모두 loadgenerator 0에서 같은 상품을 조회하고 수동으로 주문했다. 결제 복제 수를 1 → 0 → 1로 변경했다. 기대 사건은 `paymentservice`에 적용된 `payment-down-v1`의 CRITICAL 중단 1건이다. T1·T3은 배포 변경 성공 응답, T2·T4는 Collector에 저장된 사건 개방·복구 시각이다. 아래 시각은 당일 UTC이며 지연 단위는 초다. 미탐의 사건 시각·지연은 공란이다.

| 실행 ID | 정상 대조 | T1 주입 | T2 최초 탐지 | T3 해제 | T4 사건 복구 | 탐지 / 복구 지연(s) | 대응 사건 ID | 예상 밖 사건·오탐 | 미탐 / 유효 주입 | 결과 | 원자료·화면 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| [e2-payment-live-01][a] | UP, 주문 성공 | 13:54:17.340874 | | 13:55:18.059162 | | | 없음 | 없음 · 0건 | 1 / 1 | 불합격 | [표본·사건][a-db] · [화면][a-caps] |
| [e2-payment-live-02][b] | UP, 주문 성공 | 13:56:30.912751 | 13:56:50.026349 | 13:56:55.789598 | 13:57:15.021117 | 19.113598 / 19.231519 | 415adeb0-d292-4a38-81cb-4ae2ef0cc8c8 | 없음 · 0건 | 0 / 1 | 합격 | [표본·사건][b-db] · [화면][b-caps] |

### 01 · 중단은 유효했고 결제 사건은 열리지 않았다

[사전 기준][a]과 [실행 계획][a-plan]을 적용했다. 정상 주문 완료 후 13:54:17.046에 캡처한 화면은 UP, 사건 0건이었다. 중단 중 Kubernetes의 결제 희망 복제 수와 Ready 엔드포인트는 0이었다. 상품은 계속 조회됐고, 주문은 결제 포트 연결 거부로 실패했다. 체크아웃 서비스 자체의 독립 TCP 연결은 성공했다. [정상 화면][a-normal] · [장애 시 배포 상태][a-k8s] · [체크아웃 대조][a-control]

Agent 표본 20건(seq 119–138)의 원문과 DB 행을 대조했다. 주입과 해제 사이 12주기 중 첫 주기는 Ready 0과 TCP 성공, 다음 11주기는 Ready 결측과 TCP 오류였다. 독립 조회에서 Kubernetes가 빈 EndpointSlice를 `endpoints: null`로 반환하는 것을 확인했다. 실행 당시 Agent는 이 값을 순회하다가 Ready 조회 오류로 처리했다. Collector의 3주기 연속 실패 조건을 만족하는 짝 표본은 0건이었다. [Agent 원문][a-agent] · [DB 행][a-db] · [독립 EndpointSlice 조회][a-slice] · [중단 중 API][a-during]

실행 스크립트의 탐지 한도 60초와 독립 기준의 종료 시각(T1+120초와 T3 중 이른 시각) 모두에서 대응 사건이 없었다. DB 사건 0건, 중복 0건, 정상·주입 중 예상 밖 결제 사건 0건이다. 따라서 유효 주입 1회 중 미탐 1회다. T3 뒤 13:55:30.005에 Ready 1과 TCP 성공이 관측되고 주문도 다시 완료됐다. 탐지 사건이 한 번도 열리지 않아 사건 복구 T4와 복구 지연은 측정할 수 없었다. 화면도 서비스 UP과 빈 사건 목록을 보여준다. [타임라인][a-time] · [원복 후 API][a-restored] · [원복 후 화면][a-after]

01의 장애 중 실시간 스크린샷은 확보되지 않았다. 캡처 기록에는 당시의 UNKNOWN API 응답으로 나중에 재현한 화면이 별도 표시돼 있다. 정상 대조 시작 전 장바구니 OOM으로 중단된 사전 점검은 주입이 없어 분모에서 제외했다. [화면 출처][a-caps] · [사전 점검][a-pre]

### 02 · 빈 EndpointSlice 처리 수정 후 재실행

[독립 기준][b]은 13:56:06.431915, [실행 시작][b-plan]은 13:56:29.324323이다. 두 실행에 적용된 Agent 파일의 SHA-256 접두사는 각각 `6adbfecf5dae`, `a0c8d990dbd1`이다. Collector와 탐지 코드의 해시는 두 번 모두 같았다. 두 번째 Agent는 정상적으로 읽은 빈 Slice를 Ready 0으로 처리한다. [01 실행 버전][a-runtime] · [02 실행 버전][b-runtime]

결제 장애 중 새 사건 1건이 열렸고, 다음 주기 조회에서도 같은 ID가 열려 있었다. 정상·장애·복구 화면의 상태는 UP → DOWN → UP이었고, 장애·복구에 같은 CRITICAL 사건이 표시됐다. PNG와 캡처 메타데이터의 SHA-256을 대조했다. [중단 중 반복 조회][b-repeat] · [정상 화면][b-normal] · [장애 화면][b-down] · [복구 화면][b-after] · [캡처 기록][b-caps]

지정 출발지의 DB 표본 122~124(seq 5~7)는 서로 다른 5초 주기의 Ready 0·TCP 오류였다. 124의 수신 시각이 T2와 일치했다. 표본 128~129(seq 11~12)는 Ready 1·TCP 성공이었고, 129의 수신 시각이 같은 사건의 T4와 일치했다. 29개 Agent 표본(seq 3~31)을 DB와 비교했으며, 최종 사건 행은 1개, 중복은 0개였다. T1과 T3 사이에 읽은 배포 희망 복제 수는 0, 원복 후에는 1이었다. [Agent 원문][b-agent] · [DB 표본·사건][b-db] · [열린 사건][b-open] · [종료된 사건][b-event] · [배포 중단][b-k8s] · [원복][b-k8sup] · [조작 시각][b-time]

결제 상태 복구와 주문 재개 시점에는 차이가 있었다. T4 뒤 첫 checkout은 13:57:16.497800에 결제 연결 거부로 HTTP 500이었다. 2~11번째 사용자 흐름은 홈 GET이 장바구니 포트 7070 연결 거부로 실패해 주문 단계에 도달하지 못했다. 장바구니 Pod에는 13:57:32 OOMKilled와 13:57:55 재시작이 기록됐다. 이는 원복 중 확인한 별도 실제 장애다. 결제 전용 사건 목록에 추가 ID는 없었다. [첫 checkout][b-first] · [재시도 2][b-try2] · [재시도 11][b-try11] · [장바구니 Pod][b-cart]

최초 성공 주문 완료는 13:58:50.942263이었다. T3부터 **115.152665초**, T4부터 **95.921146초**로 원복 관측 종료(T3+120초) 전에 완료됐다. 재시도 사이의 무요청 시간도 포함한 값이다. T4는 독립 TCP 점검 기준 복구를 나타낸다. [최초 성공 주문][b-req3] · [실행 결과][b-result]

### 정상 대조 분모와 오탐·미탐

결제 probe 관측 시간은 사전 기준에 따라 실행 시작 뒤 첫 정상 표본 UTC부터 T1 직전까지로 계산했다. 양쪽 모두 이 구간에 빠진 5초 주기가 없었다. 실행 계획상 시작부터 T1까지의 경과는 각각 24.730192초와 1.588428초다. 결제 API·DB에서 조사한 정상 및 주입 구간의 예상 밖 사건 ID는 두 실행 모두 없었다.

| 실행 | 첫 정상 표본 UTC ~ T1 | 정상 probe 성공/시도 | 정상 오탐 / 관측 시간 | 주입 중 오탐 | 중복 | 미탐 / 유효 주입 |
|---|---|---:|---|---:|---:|---|
| 01 | 13:53:55.002000 ~ 13:54:17.340874 | 5/5 | 0건 / 22.338874초 (0.00620524시간) | 0건 | 0건 | 1/1 |
| 02 | 13:56:30.000000 ~ 13:56:30.912751 | 1/1 | 0건 / 0.912751초 (0.00025354시간) | 0건 | 0건 | 0/1 |
| 전체 | 두 구간 합산 | 6/6 | 0건 / 23.251625초 (0.00645878시간), 관측률 0건/시간 | 0건 | 0건 | 1/2 |

각 Agent 버전당 유효 주입은 한 번이다. 정상 관측 23.25초와 버전이 다른 두 실행으로 일반적인 오탐률이나 수정 후 탐지 신뢰도를 추정할 수 없다. 결제 전용 사건·단일 노드·수동 주문에 한정한 결과다. 호스트와 Collector의 시각차는 단발 조회에서 01 −9.265~+112.015ms, 02 −5.641~+78.348ms 범위였으며 T1/T3과 T2/T4는 서로 다른 시계에서 기록됐다. [01 시각 근거][a-runtime] · [02 시각 근거][b-runtime]

### 요청 관측 창

체크아웃 대조는 결제 probe와 별도로 각 구간에서 한 번씩 `checkoutservice:5050`에 연결했다. 01의 정상·중단·원복 시각은 13:53:53.084321 / 13:55:04.890790 / 13:55:33.999657, 02는 13:56:29.729850 / 13:56:50.612190 / 13:57:16.418491이다. 여섯 시도 모두 성공했다. 지속 관측률의 분모에는 포함하지 않았다. [01 정상][a-ck1] · [01 중단][a-control] · [01 원복][a-ck3] · [02 정상][b-ck1] · [02 중단][b-ck2] · [02 원복][b-ck3]

각 셀은 상품 GET 시작~완료 및 HTTP 상태, 이어서 checkout POST 시작~완료 및 HTTP 상태다. 상품은 `OLJCESPC7Z`이며 주문 성공은 확인번호와 완료 문구로 확인했다. 아래 시간은 probe의 정상 관측 시간과 별도로 집계했다.

| 실행·구간 | 상품 GET (UTC) | 주문 POST (UTC) | 주문 ID 또는 실패 근거 |
|---|---|---|---|
| [01 정상][a-req1] | 13:53:54.959414~55.030977 · 200 | 13:53:55.065963~55.132559 · 200 | 7d11872c-e80e-11f1-a7be-4a24295767a1 |
| [01 중단][a-req2] | 13:55:04.935399~04.993034 · 200 | 13:55:05.016892~05.027287 · 500 | 결제 포트 50051 연결 거부 |
| [01 원복][a-req3] | 13:55:34.032341~34.048296 · 200 | 13:55:34.066492~34.097588 · 200 | b813d9a3-e80e-11f1-a7be-4a24295767a1 |
| [02 정상][b-req1] | 13:56:29.779569~29.792939 · 200 | 13:56:29.808860~29.842643 · 200 | d94d3764-e80e-11f1-a7be-4a24295767a1 |
| [02 중단][b-req2] | 13:56:50.638514~50.650979 · 200 | 13:56:50.664780~50.670899 · 500 | 결제 포트 50051 연결 거부 |
| [02 복구 직후][b-first] | 13:57:16.459415~16.472716 · 200 | 13:57:16.490596~16.497800 · 500 | 결제 포트 50051 연결 거부 |
| [02 원복 후 최초 성공][b-req3] | 13:58:50.809115~50.831964 · 200 | 13:58:50.909860~50.942263 · 200 | 2d6799f7-e80f-11f1-a7be-4a24295767a1 |

[a]: ../evidence/experiments/e2-payment-live-01/criteria.md
[a-plan]: ../evidence/experiments/e2-payment-live-01/run-plan.json
[a-time]: ../evidence/experiments/e2-payment-live-01/timeline.jsonl
[a-agent]: ../evidence/experiments/e2-payment-live-01/agent-observations.jsonl
[a-db]: ../evidence/experiments/e2-payment-live-01/collector-rows.json
[a-slice]: ../evidence/experiments/e2-payment-live-01/independent-down-endpointslices.json
[a-k8s]: ../evidence/experiments/e2-payment-live-01/down-k8s.json
[a-control]: ../evidence/experiments/e2-payment-live-01/down-checkout-control.json
[a-during]: ../evidence/experiments/e2-payment-live-01/collector/during-outage.json
[a-restored]: ../evidence/experiments/e2-payment-live-01/collector/restored.json
[a-normal]: ../evidence/dashboard/e2-payment-live-01/normal.png
[a-after]: ../evidence/dashboard/e2-payment-live-01/restored-without-event.png
[a-req1]: ../evidence/experiments/e2-payment-live-01/normal-requests.json
[a-req2]: ../evidence/experiments/e2-payment-live-01/down-requests.json
[a-req3]: ../evidence/experiments/e2-payment-live-01/recovered-requests.json

[a-caps]: ../evidence/dashboard/e2-payment-live-01/capture.json
[a-pre]: ../evidence/experiments/e2-payment-live-01/preflight/README.md
[a-runtime]: ../evidence/experiments/e2-payment-live-01/runtime-clocks-and-code.json
[b]: ../evidence/experiments/e2-payment-live-02/criteria.md
[b-plan]: ../evidence/experiments/e2-payment-live-02/run-plan.json
[b-runtime]: ../evidence/experiments/e2-payment-live-02/runtime-clocks-and-code.json
[b-repeat]: ../evidence/experiments/e2-payment-live-02/down-repeat-state.json
[b-normal]: ../evidence/dashboard/e2-payment-live-02/normal.png
[b-down]: ../evidence/dashboard/e2-payment-live-02/down.png
[b-after]: ../evidence/dashboard/e2-payment-live-02/recovered.png
[b-caps]: ../evidence/dashboard/e2-payment-live-02/capture.json
[b-agent]: ../evidence/experiments/e2-payment-live-02/agent-observations.jsonl
[b-db]: ../evidence/experiments/e2-payment-live-02/collector-rows.json
[b-open]: ../evidence/experiments/e2-payment-live-02/collector/open.json
[b-event]: ../evidence/experiments/e2-payment-live-02/collector/events.json
[b-k8s]: ../evidence/experiments/e2-payment-live-02/down-k8s.json
[b-k8sup]: ../evidence/experiments/e2-payment-live-02/recovered-k8s.json
[b-time]: ../evidence/experiments/e2-payment-live-02/timeline.jsonl
[b-first]: ../evidence/experiments/e2-payment-live-02/recovered-first-requests.json
[b-try2]: ../evidence/experiments/e2-payment-live-02/recovered-attempt-2-requests.json
[b-try11]: ../evidence/experiments/e2-payment-live-02/recovered-attempt-11-requests.json
[b-cart]: ../evidence/experiments/e2-payment-live-02/recovery-cartservice-pod.json
[b-req1]: ../evidence/experiments/e2-payment-live-02/normal-requests.json
[b-req2]: ../evidence/experiments/e2-payment-live-02/down-requests.json
[b-req3]: ../evidence/experiments/e2-payment-live-02/recovered-requests.json
[b-result]: ../evidence/experiments/e2-payment-live-02/result.json
[a-ck1]: ../evidence/experiments/e2-payment-live-01/normal-checkout-control.json
[a-ck3]: ../evidence/experiments/e2-payment-live-01/recovered-checkout-control.json
[b-ck1]: ../evidence/experiments/e2-payment-live-02/normal-checkout-control.json
[b-ck2]: ../evidence/experiments/e2-payment-live-02/down-checkout-control.json
[b-ck3]: ../evidence/experiments/e2-payment-live-02/recovered-checkout-control.json

### 기본 대시보드에서 결제 사건의 발생과 복구 확인

2026-11-26 전용 3노드 클러스터에서 결제 복제 수를 1 → 0 → 1로 변경했다. 기본 화면을 연 1440×900 브라우저 탭에서 새로고침 없이 세 장면을 기록했다. 아래 시각은 UTC다.

| 장면 | 화면 캡처 시각 | 결제와 장애 패널 |
|---|---|---|
| [정상](../evidence/dashboard/payment-incident-live-01/normal.png) | 05:36:04.543 | 10개 서비스 UP, 현재 장애 0건 |
| [중단](../evidence/dashboard/payment-incident-live-01/down.png) | 05:36:24.517 | 결제 DOWN, 체크아웃 WARN, 나머지 8개 UP. 현재 장애에 결제 중단 1건과 결제로 향하는 TCP 경로 실패 2건 |
| [복구](../evidence/dashboard/payment-incident-live-01/recovered.png) | 05:36:49.601 | 10개 서비스 UP, 현재 장애 0건. 같은 결제 사건이 최근 복구에 한 번 표시됨 |

결제 사건 ID는 `b96293ea-4daf-4757-8d02-8e48878332a6`이다. 복제 수를 0으로 변경한 응답(05:36:04.661)부터 중단 판정(05:36:20.065)까지 약 15.4초, 원복 응답(05:36:24.610)부터 복구 판정(05:36:45.009)까지 약 20.4초였다. 캡처 시점은 각 판정보다 약 4.5초, 4.6초 뒤였다. 캡처 시각은 브라우저 호스트, 판정 시각은 Collector VM의 시계 기준이다.

Collector의 SQLite를 읽기 전용으로 대조했다. 발생 표본 90166·90175·90187은 5초 간격으로 Ready 0개와 TCP Timeout·오류·오류를 기록했다. 복구 표본 90227·90235는 모두 Ready 1개와 TCP 성공을 기록했다. 경로 사건 2건도 각각 복구됐고 결제 Deployment는 Ready 1/1로 돌아왔다. [브라우저 응답과 배포 기록](../evidence/dashboard/payment-incident-live-01/capture.json) · [원표본 독립 대조](../evidence/dashboard/payment-incident-live-01/collector-check.json)

## E3 · 체크아웃에서 결제로 가는 TCP 연결 지연

**e3-live-01 합격.** 2026-11-25 14:05 KST, 전용 단일 노드 kind에서 checkout Pod의 결제 방향에 350ms 지연을 적용했다. 지연 중 새 TCP 연결 3회는 **350.535~351.124ms**, 별도 Pod에서 같은 결제 포트로 연결한 대조 3회는 **0.262~0.344ms**였다. 결제 서비스는 세 단계에서 UP이었고, 체크아웃 경로의 경고 한 건이 같은 ID로 복구됐다. 아래 시각은 모두 당일 UTC다. [사전 판정 기준](../evidence/experiments/e3-live-01/criteria.md) · [이미지·Pod UID](../evidence/experiments/e3-live-01/deployment.json) · [독립 검산](../evidence/experiments/e3-live-01/independent-check.json)

| 사건 ID | T1 지연 적용 확인 | T2 WARNING 개방 | T3 원복 확인 | T4 같은 사건 복구 | 탐지 / 복구 지연 |
|---|---|---|---|---|---|
| `75212eef-2e5f-4a8b-9cdc-ef7faa6637e8` | 05:05:38.941292 | 05:05:50.360508 | 05:05:54.462885 | 05:06:00.031058 | 11.419216초 / 5.568173초 |

T1·T3은 실험 호스트에서 적용·원복을 확인한 시각이고 T2·T4는 Collector 시각이다. 5초 주기의 성공 표본 **60, 62, 64**가 각각 350.535, 351.124, 351.096ms여서 `path-latency-v1`이 경고를 열었다. 원복 후 표본 **66, 68**은 0.256, 0.272ms로 복구 기준인 250ms 이하를 연속 충족했다. 각 표본의 출발지 Pod UID, Agent 기동 ID, 순번, 관측 시각과 지연값을 두 probe 로그와 대조했다. [시간 기록](../evidence/experiments/e3-live-01/timeline.jsonl) · [표본과 수신 시각](../evidence/experiments/e3-live-01/history.json) · [checkout 로그](../evidence/experiments/e3-live-01/checkoutservice-agent.jsonl) · [대조 로그](../evidence/experiments/e3-live-01/payment-probe-agent.jsonl)

| TCP 관측 창 | checkout 성공/시도 · 구간 p95 | payment-probe 성공/시도 · 구간 p95 | 주문 POST /cart/checkout |
|---|---:|---:|---|
| 정상 05:05:07.084694 ~ T1 | 6/6 · 0.296ms | 6/6 · 0.388ms | [정상 주문](../evidence/experiments/e3-live-01/normal-order.json) 05:05:06.162167~07.069695 · 200 · 907.528ms |
| 지연 T1 ~ T3 | 3/3 · 351.124ms | 3/3 · 0.344ms | [지연 중 주문](../evidence/experiments/e3-live-01/delay-order.json) 05:05:41.329797~41.723735 · 200 · 393.938ms |
| 원복 T3 ~ 05:06:05.194141 | 3/3 · 0.272ms | 3/3 · 0.336ms | [복구 후 주문](../evidence/experiments/e3-live-01/restored-order.json) 05:06:05.056538~05.073978 · 200 · 17.440ms |

구간별 p95는 성공 연결의 최근접 순위로 계산했다. 24개 표본 모두 성공했고 timeout·error·unknown은 각각 0건이다. 세 주문의 확인번호가 모두 달랐다. 정상 주문 완료 직후 TCP 기준 창을 시작했다. 그 전 준비 시도 2회는 장바구니 조회에서 HTTP 500으로 끝났다. 첫 시도는 EOF, 다음 시도는 cartservice:7070 연결 거절이었다. 주문 1건씩의 HTTP 경과에는 앱 처리와 다른 서비스 호출도 포함돼 지연 주입에 따른 주문 성능 차이를 추정하기 어렵다. [준비 구간 frontend 로그](../evidence/experiments/e3-live-01/preflight-frontend.json)

**주입 범위와 원복.** checkout Pod UID와 CRI sandbox의 netns inode `4026536677`을 교차 확인했다. 해당 netns의 eth0에서 결제 ClusterIP `10.96.98.113:50051/TCP`로 향하는 IPv4 패킷에만 지연 큐를 연결했다. SYN용 큐의 전송 카운터는 **0→3**, 나머지 일치 패킷 큐는 **0→19**였다. 적용 시간은 15.522초였고 원복 직후 eth0는 처음과 같은 `noqueue`였다. 이번 실행의 활성 필터 조회는 root에서 수행해 세부 출력이 비었다. SYN 매칭의 실측 근거는 분리한 큐의 카운터와 실제 세 연결이다. 재현 CLI는 활성 qdisc의 parent에서 필터도 읽는다. [사전 환경](../evidence/experiments/e3-live-01/preflight.json) · [규칙](../experiments/e3_queue.sh) · [적용 직후](../evidence/experiments/e3-live-01/queue-active.json) · [해제 직전](../evidence/experiments/e3-live-01/queue-before-release.json) · [원복 전 기준](../evidence/experiments/e3-live-01/queue-before.json) · [원복 결과](../evidence/experiments/e3-live-01/queue-restored.json)

**화면과 오탐·미탐.** 정상 대조 31.857초 동안 두 경로의 신규 오탐 0건, 유효 주입 1회에서 미탐 0/1, 중복 0건이었다. 전체 관측 58.109초 동안 결제·CPU·Heartbeat 신규 사건은 각각 0건이었다. 세 단계 모두 노드 Heartbeat는 HEALTHY였고, 이전 E1·E2의 사건 및 복구 기록도 남아 있었다. 15분 창을 화면의 조회 시각별로 다시 계산하면 checkout p95는 정상 0.377ms(26회), 경고 351.096ms(35회), 복구 351.096ms(37회)다. 복구 화면의 최신 연결은 0.272ms이고 15분 창에는 지연 표본이 아직 들어 있다. 세 화면 모두 대조 경로는 NORMAL이었다. 단일 노드·한 번의 주입으로 장기 오탐률이나 다중 노드에서의 결과를 추정할 수 없다. [DB 사건 범위 조회](../evidence/experiments/e3-live-01/events-in-window.json) · [기존 사건과 복구 후 상태](../evidence/experiments/e3-live-01/restored-other-state.json) · [15분 창 원자료](../evidence/experiments/e3-live-01/ui-window-history.json) · [정상 화면](../evidence/dashboard/e3-live-01/normal.png) · [경고 화면](../evidence/dashboard/e3-live-01/warn.png) · [복구 화면](../evidence/dashboard/e3-live-01/recovered.png)

클러스터 없이 저장된 증거를 검산할 수 있다. 실제 재현에는 기존 자료를 보존하도록 새 실행 ID를 사용한다. [재현 명령과 환경](../experiments/README.md)

### 기본 대시보드에서 경로 지연 식별

2026-11-26 전용 3노드 클러스터에서 체크아웃 Pod가 결제 Service의 TCP 50051로 보내는 패킷에 350ms 지연을 적용했다. 같은 기본 대시보드 탭에서 체크아웃을 선택하고 전체 사건을 관측했다. 아래 시각은 UTC다.

| 장면 | 캡처 시각 | 화면의 서비스 상태와 사건 |
|---|---|---|
| [정상](../evidence/dashboard/path-delay-overview-live-01/normal.png) | 05:48:49.988 | UP 10개, 현재 장애 0건 |
| [지연](../evidence/dashboard/path-delay-overview-live-01/delay.png) | 05:49:34.611 | 체크아웃과 결제 두 행에 WARN이 표시되고 현재 장애 1건에 `checkoutservice → paymentservice:50051 (TCP)`, 250ms 초과 기준, 세 실측값이 표시됨 |
| [복구](../evidence/dashboard/path-delay-overview-live-01/recovered.png) | 05:49:44.450 | UP 10개, 현재 장애 0건. 최근 복구 패널에 같은 사건 ID와 연속 성공값 두 건이 표시됨 |

사건 `8902ce53-fd00-488d-b559-901c03787e8f`은 표본 21022·21024·21026에서 새 TCP 연결 시간이 **351.375, 353.330, 352.328ms**로 3회 연속 250ms를 넘자 열렸다. 같은 세 주기 동안 독립 Pod에서 같은 목적지로 측정한 값은 **0.696, 0.807, 1.907ms**였다. 결제의 독립 가용성은 UP을 유지했다. 두 서비스 행의 WARN은 동일한 경로 사건을 가리킨다. 상단 p95 차트는 선택한 서비스에 대한 별도 점검 지연을 집계한다. [지연 근거 상세](../evidence/dashboard/path-delay-overview-live-01/delay-detail.png) · [원표본 대조](../evidence/dashboard/path-delay-overview-live-01/collector-check.json)

큐의 적용 확인부터 사건 개방까지 약 14.76초(05:49:15.591 → 05:49:30.352), 원복 확인부터 사건 복구까지 약 4.97초(05:49:35.032 → 05:49:40.002)였다. 복구 표본 21027·21029의 연결 시간은 **0.393, 0.841ms**였다. 조작 시각은 실험 호스트에서, 판정 시각은 Collector에서 기록했다. 주입 전후의 큐는 동일한 `noqueue`였고 종료 후 루트 필터는 비어 있었다. [큐 상태와 패킷 통계](../evidence/dashboard/path-delay-overview-live-01/queue.json) · [복구 근거 상세](../evidence/dashboard/path-delay-overview-live-01/recovered-detail.png)

## E4 · 체크아웃에서 결제로 가는 TCP 연결 실패

**e4-live-01 합격.** 2026-11-25 16:55~16:56 KST, 단일 노드 전용 kind에서 checkout Pod의 결제 TCP 경로에 한 번 패킷 손실을 적용했다. 주입 중 대상은 5회 모두 1초 연결 제한을 넘겼고, 별도 Pod의 payment-probe는 같은 결제 포트에 5회 모두 성공했다. 결제 서비스 상태는 세 화면에서 모두 UP이었다. 아래 시각은 당일 UTC다. [사전 기준](../evidence/experiments/e4-live-01/criteria.md) · [실행 환경](../evidence/experiments/e4-live-01/preflight.json) · [독립 검산](../evidence/experiments/e4-live-01/independent-check.json)

| 사건 ID · 규칙 | T1 적용 확인 | T2 CRITICAL | T3 원복 확인 | T4 같은 사건 복구 | 탐지 / 복구 지연 |
|---|---|---|---|---|---|
| `10d12f10-28e4-4b6e-92cf-47272f9958bc` · `path-failure-v1` | 07:55:52.745242 | 07:56:06.009821 | 07:56:17.479771 | 07:56:25.006790 | 13.264579초 / 7.527019초 |

T1·T3은 호스트에서 적용·원복을 확인한 시각이고, T2·T4는 해당 표본의 Collector 수신 시각이다. 개방 근거는 07:55:55.004, 07:56:00.005, 07:56:05.002에 관측한 timeout 표본 **2068, 2070, 2072**다. 원복 후 표본 **2077, 2079**가 각각 0.248ms, 0.097ms에 성공하면서 같은 사건이 닫혔다. 각 표본을 Agent 기동 ID·순번·Pod UID로 양쪽 로그와 대조했다. [시간 기록](../evidence/experiments/e4-live-01/timeline.jsonl) · [경로 표본](../evidence/experiments/e4-live-01/history.json) · [대상 로그](../evidence/experiments/e4-live-01/checkoutservice-agent.jsonl) · [대조 로그](../evidence/experiments/e4-live-01/payment-probe-agent.jsonl)

| 관측 창 | checkout 성공/시도 · 구간 p95 | 독립 대조 성공/시도 · 구간 p95 | 실제 주문 클라이언트 |
|---|---|---|---|
| 정상 07:55:20.962710 ~ T1 | 6/6 · 0.461ms | 6/6 · 0.291ms | [HTTP 200 · 확인번호 발급](../evidence/experiments/e4-live-01/normal-order.json), 0.685초 |
| 주입 T1 ~ T3 | 0/5 · p95 결측 · timeout 5건, 오류율 100% | 5/5 · 0.304ms | [checkout 응답 대기 시간 초과](../evidence/experiments/e4-live-01/failure-order.json), 20.002초 |
| 원복 T3 ~ 07:56:28.168525 | 2/2 · 0.248ms | 2/2 · 0.236ms | [HTTP 200 · 새 확인번호 발급](../evidence/experiments/e4-live-01/restored-order.json), 0.016초 |

정상 주문이 끝난 직후 기준 창을 열었다. 주입 중 주문은 홈·상품·장바구니에서 각각 HTTP 200을 받은 뒤 07:55:57.125921에 checkout POST를 보냈다. **클라이언트는 HTTP 응답 없이 시간 초과**했다. 같은 POST의 frontend 요청 ID `e55e078c-3c95-4df3-a266-6527bfb84149`에는 원복 직후인 07:56:18.131에 `context canceled`와 HTTP 500 종료가 기록됐다. 이 요청의 주문 확인번호는 발급 여부를 확인할 수 없었다. 주입 전 별도의 준비 시도 4회는 홈 GET에서 HTTP 500으로 끝났다. 해당 시간에 cartservice가 07:54:09 OOMKilled 후 재시작했으며 장바구니 조회가 실패했다. cartservice가 Ready로 돌아온 뒤 정상 주문을 확인하고 실험을 시작했다. [단계별 주문 시도](../evidence/experiments/e4-live-01/order-attempts.jsonl) · [서버 로그·장바구니 종료 기록](../evidence/experiments/e4-live-01/app-window.json)

24.735초간 checkout Pod의 결제 ClusterIP `10.96.98.113:50051/TCP` 규칙에서 SYN 5개, 나머지 일치 패킷 8개가 손실됐다. 원복 직후와 종료 후 재조회에서 같은 Pod UID·netns의 eth0가 기본 `noqueue`로 돌아왔음을 확인했다. 31.783초의 정상 기준 창에서 경로 오탐 0건, 유효 주입 1회에서 미탐 0/1, 같은 실패 사건 중복 0건이었다. 전체 관측 67.206초간 결제·CPU·Heartbeat 신규 사건은 각각 0건이었다. [필터 매칭과 큐 카운터](../evidence/experiments/e4-live-01/queue-before-release.json) · [원복](../evidence/experiments/e4-live-01/queue-restored.json) · [종료 후 재조회](../evidence/experiments/e4-live-01/postcheck.json) · [DB 신규 사건](../evidence/experiments/e4-live-01/events-in-window.json)

FAILED 화면에서 대상의 최근 15분 오류율은 3/148(2.03%), 성공 표본 p95는 0.463ms였다. 주입 구간만 계산하면 5/5가 timeout이어서 성공 p95는 결측이다. 기존 E3 지연 사건 `75212eef-2e5f-4a8b-9cdc-ef7faa6637e8`의 개방·복구 시각 및 E1·E2 사건도 보존됐다. 한 번의 실환경 주입은 timeout 연속 사례를 검증한다. 혼합 error·timeout, 중복·누락, 오래된 표본과 두 규칙의 동시 개방은 별도 임시 DB 테스트로 확인했다. [15분 원자료](../evidence/experiments/e4-live-01/ui-window-history.json) · [이전 사건 보존](../evidence/experiments/e4-live-01/collector-upgrade.json) · [정상](../evidence/dashboard/e4-live-01/normal.png) · [실패](../evidence/dashboard/e4-live-01/failed.png) · [복구](../evidence/dashboard/e4-live-01/recovered.png) · [경계 조건 테스트](../src/collector/test_paths.py) · [재현 및 오프라인 검산](../experiments/README.md)

### 기본 대시보드에서 경로 차단과 서비스 중단 구분

2026-11-26 전용 3노드 클러스터에서 체크아웃 Pod의 결제 Service 방향(TCP 50051)만 차단했다. 같은 포트에 독립 Pod가 연결하는 경로를 대조군으로 두고, 기본 대시보드의 동일한 탭에서 세 장면을 캡처했다. 아래 시각은 UTC다.

| 장면 | 화면 캡처 시각 | 상태와 판정 근거 |
|---|---|---|
| [정상](../evidence/dashboard/path-failure-overview-live-01/normal.png) | 05:59:14.961 | 서비스 10개 UP, 현재 장애 0건. 대상과 대조 경로 모두 연결 성공 |
| [차단](../evidence/dashboard/path-failure-overview-live-01/blocked.png) | 05:59:49.524 | 체크아웃·결제 두 행이 WARN, DOWN 0개. 현재 장애에는 `checkoutservice → paymentservice:50051 (TCP)`의 CRITICAL 사건 1건과 연속 Timeout 3건이 표시됨 |
| [복구](../evidence/dashboard/path-failure-overview-live-01/recovered.png) | 05:59:59.749 | 10개 서비스 UP, 현재 장애 0건. 같은 경로 사건이 최근 복구에 한 번 표시됨 |

경로 사건 ID는 `ef728f00-3685-473e-8c17-5f9b3fefa55a`다. 5초 주기의 세 표본(21268·21270·21272)이 모두 시간 초과였던 05:59:45.995에 사건이 열렸다. 같은 세 주기에 독립 경로에서 결제 포트로 새 연결을 여는 데 걸린 시간은 **0.684, 3.662, 1.385ms**였다. 결제 가용성 점검은 세 번 모두 Ready 1개와 TCP 성공을 기록했다. 두 행의 WARN은 같은 경로를 가리키며, 가용성 사건 조회에서 신규 결제 중단은 0건이었다. 이 실행은 TCP 연결과 가용성 판정을 검증했다. [차단 근거 상세](../evidence/dashboard/path-failure-overview-live-01/blocked-detail.png) · [독립 SQLite 대조](../evidence/dashboard/path-failure-overview-live-01/collector-check.json)

차단 적용 확인(05:59:32.487)부터 사건이 열릴 때까지 약 **13.51초**였다. 원래 큐와 빈 필터를 확인한 시점(05:59:49.923)부터 약 **5.09초** 뒤인 05:59:55.015에 연결 시간 **0.395ms와 1.008ms**(21273·21275)를 근거로 사건이 닫혔다. 큐 조작·캡처는 호스트 시계, 사건 판정은 Collector 시계로 기록했다. [큐 원복 기록](../evidence/dashboard/path-failure-overview-live-01/queue.json) · [복구 근거 상세](../evidence/dashboard/path-failure-overview-live-01/recovered-detail.png)

## E5 · 실제 워커 VM 중지와 주문 복구

결제를 실행하는 워커 B를 멈추고, 별도 서버에서 두 가지를 지켜봤다. 워커의 생존 신호는 언제 끊기는가? 고객은 언제 다시 주문을 마칠 수 있는가? [세 VM의 배치와 관측 흐름](../docs/e5-architecture.png)

**e5-live-01 합격.** 노드는 VM 복귀 후 15.495초에 같은 사건으로 복구됐다. 첫 240초 창에서는 복구 주문 성공이 없었고, 연장 관측에서 VM 복귀 15분 9.054초 후 첫 성공 주문을 확인했다. 2026-11-25, 독립적인 Lima VM 세 대에서 `e5-worker-b` 한 대를 중지했다가 다시 기동했다. 중지 대상의 유일한 앱 Pod는 paymentservice였다. Collector와 로컬 DB 볼륨은 e5-server에서 계속 동작했다. 아래 시각은 UTC이며 VM 전원은 호스트, 사건은 Collector에서 기록했다. [사전 기준](../evidence/experiments/e5-live-01/criteria.md) · [세 VM의 식별자](../evidence/experiments/e5-live-01/vm-initial.json) · [중지 전 배치와 PV](../evidence/experiments/e5-live-01/normal-cluster.json)

| 실제 중지 | T1 정지 확인 | T2 SUSPECTED · WARNING | T3 같은 VM Running 확인 | T4 같은 사건 복구 | T2−T1 / T4−T3 |
|---|---|---|---|---|---|
| 1회 · `e5-worker-b` | 14:44:37.236928 | 14:44:51.037056 | 14:45:20.971685 | 14:45:36.467083 | 13.800128초 / 15.495398초 |

사건 ID는 `1d764b91-e827-4132-b8e1-4ca7783db8d6`이다. 중지 요청은 14:44:31.982140, 마지막 유효 Heartbeat는 표본 **78**(수신 14:44:30.068002)이었다. 판정은 마지막 수신 **20.969054초 후**였다. 복귀한 Agent의 새 기동에서 표본 **104**(순번 1, 수신 14:45:31.556457), **107**(순번 3, 수신 14:45:36.467083)이 수용됐고 두 번째 수신에 같은 사건이 닫혔다. 정지 확인부터 재기동 요청까지 e5-server·e5-worker-a는 각각 9건·8건의 유효 Heartbeat를 보냈고 Collector 상태 조회는 8/8회 성공했다. 정상 대조 30.329초 동안 세 노드의 신규 오탐 0건, 유효 중지 1회 중 미탐 0/1, 대상 중복 0건이었다. [시간 기록](../evidence/experiments/e5-live-01/timeline.jsonl) · [중지 로그](../evidence/experiments/e5-live-01/vm-stop.log) · [복귀 로그](../evidence/experiments/e5-live-01/vm-start.log) · [Heartbeat 원자료](../evidence/experiments/e5-live-01/heartbeats.json) · [첫 관측 창 검산](../evidence/experiments/e5-live-01/first-window-check.json)

**노드 복귀와 서비스 복구.** 노드 Ready는 14:45:19에 Unknown, 14:45:29에 True로 전환됐다. 워커의 machine-id 및 Node UID가 일치했고 OS boot ID는 바뀌었다. 대상 Pod `paymentservice-67587b995d-k9m94`의 UID `f90dc1ef-7b5b-4704-9ff3-39624f0e2b67`와 노드는 유지됐다. 컨테이너 재시작 횟수는 0→1, Pod IP는 10.42.2.2→10.42.2.5였다. 관측한 구간에서 타 노드 재배치는 없었다. 독립 결제 probe와 checkout 경로에서 각각 실제 연결 실패가 관측됐다. 결제 가용성 사건은 14:45:30.013753에 열리고 14:45:45.022121에 복구됐다. 같은 시간의 경로 실패 2건과 결제 장애 1건은 한 워커 정지의 서비스 영향으로 분류했다. [재기동 직전 배치](../evidence/experiments/e5-live-01/before-restart-cluster.json) · [복귀 후 배치](../evidence/experiments/e5-live-01/recovered-cluster.json) · [결제 표본·파급 사건](../evidence/experiments/e5-live-01/collector-effects.json) · [두 경로 사건](../evidence/experiments/e5-live-01/final-path-state.json) · [정상](../evidence/dashboard/e5-live-01/normal.png) · [노드 단절](../evidence/dashboard/e5-live-01/suspected.png) · [노드 복구](../evidence/dashboard/e5-live-01/recovered.png)

**주문 영향.** 정상 주문의 확인번호는 `a7942aa0-e8de-11f1-9c72-1221c5534f55`였다. 워커 정지 중 홈·상품·장바구니는 HTTP 200을 반환했고 checkout POST는 14:44:53.653927~14:45:13.656205에 응답을 기다리다 클라이언트의 20초 제한에 도달했다. 결제 상태가 UP으로 돌아온 후 첫 240초 주문 관측 창에도 확인번호가 없었다. 재시도 14건 중 checkout 응답 시간 초과 8건, 장바구니 조회로 인한 홈 GET HTTP 500이 6건이었다. e5-server의 cartservice에는 14:45:51 OOMKilled(종료 코드 137)가 기록됐다. 이 장애는 구성 요소와 시각을 구분해 기록했으며 워커 중지와의 인과관계는 확인할 수 없다. [정상 주문](../evidence/experiments/e5-live-01/normal-order.json) · [중지 중 주문](../evidence/experiments/e5-live-01/suspected-order.json) · [모든 주문 시도](../evidence/experiments/e5-live-01/order-attempts.jsonl) · [장바구니 상태](../evidence/experiments/e5-live-01/checkout-diagnostics.json) · [frontend 요청 로그](../evidence/experiments/e5-live-01/app-window.json)

14:47:39의 checkout Pod에서는 결제 ClusterIP TCP 50051 연결이 ESTAB인 상태로 송신 큐 503바이트, 재전송 949바이트가 남아 있었다. 같은 시각 새 TCP 연결은 성공했다. 기존 연결의 재전송이 주문 지연과 함께 관측됐으나 소켓 표본만으로 개별 주문을 그 연결에 귀속할 수 없다. [소켓 조회](../evidence/experiments/e5-live-01/checkout-tcp-after-reboot.txt) · [재현 절차](../experiments/README.md)

한 물리 호스트의 서로 다른 게스트 OS 세 대에서 워커 한 대를 한 번 정지한 결과다. 복구 Heartbeat 107의 Agent 관측 UTC가 Collector 수신 UTC보다 약 109ms 앞서, 만료·복구 판정은 Collector 수신 시각으로 계산했다. Kubernetes와 결제 API의 상태 변화는 조회 간격 안에서 일어날 수 있다. 임시 DB 수용 시험에서도 다른 두 노드의 정상 유지, 기동 교체 전 표본·중복 표본 제외, 같은 ID 복구와 장애 당시 Pod UID 보존을 별도로 확인했다. [관측 기록](../evidence/experiments/e5-live-01/observations.jsonl) · [합성 API 시험](../experiments/test_e5_contract.py)

**연장 관측.** 첫 창의 마지막 클러스터 조회는 14:49:37.217558에 끝났고 연장 창의 첫 조회는 14:49:59.623900에 시작했다. 호스트 조회 공백은 22.406초였고, 이 사이에도 Collector에는 각 노드별로 유효 Heartbeat 4건씩 기록됐다. 이후 10초 간격으로 상태를 조회하고, 같은 워커를 기동한 상태에서 45초 간격으로 실제 주문을 시도했다. [연장 조회 기록](../evidence/experiments/e5-live-01/observations-extended.jsonl)

연장 창에서 결제를 시도한 15건 중 checkout 응답 시간 초과 12건, 홈 GET HTTP 500이 2건이었다. 직전 주문은 15:00:04.853427에 시간 초과로 끝났다. **15번째 주문은 15:00:30.025840 UTC(11월 26일 00:00:30 KST)에 HTTP 200과 확인번호 `f4a48678-e8e0-11f1-9c72-1221c5534f55`를 받았다.** 워커 Running 확인(T3) 후 909.054155초, 노드 사건 복구(T4) 후 893.558757초에 관측한 첫 성공이다. 시도 사이에는 주문 가능 여부를 측정하지 않았다. 앱·노드 재시작을 추가로 요청하지 않았으며 checkoutservice 컨테이너 재시작 횟수는 0이었다. 성공 후 결제 소켓은 앞선 55486과 다른 로컬 포트 39770에서 송신 대기 0바이트, 재전송 0으로 관측됐다. 동일 VM 복귀·같은 사건 복구·실제 주문 성공을 포함한 최종 오프라인 검산이 통과했다. [성공 주문](../evidence/experiments/e5-live-01/extended-order.json) · [성공 후 소켓](../evidence/experiments/e5-live-01/checkout-sockets-after-order.json) · [최종 VM 식별](../evidence/experiments/e5-live-01/vm-final.json) · [연장 Heartbeat 이력](../evidence/experiments/e5-live-01/heartbeats-extended.json) · [독립 최종 검산](../evidence/experiments/e5-live-01/independent-check.json)

### 기본 대시보드에서 워커와 결제의 상태 구분

2026-11-26 전용 3노드 클러스터에서 결제 Pod가 배치된 `e5-worker-b` VM을 실제 중지하고 동일 VM을 재기동했다. Collector는 `e5-server`, 독립 결제 probe는 `e5-worker-a`에서 계속 실행됐다. 아래는 기본 대시보드의 같은 탭에서 결제를 선택해 촬영한 화면과 UTC 시각이다.

| 화면 | 캡처 시각 | 서로 독립적으로 관측된 상태 |
|---|---|---|
| [정상](../evidence/dashboard/node-stop-overview-live-01/normal.png) | 06:07:52.421 | 노드 3대 HEALTHY, 서비스 10개 UP. 결제 Ready 1개와 TCP 성공 |
| [노드 중지](../evidence/dashboard/node-stop-overview-live-01/stopped.png) · [노드 사건 상세](../evidence/dashboard/node-stop-overview-live-01/stopped-detail.png) | 06:08:12.080 | 워커 Heartbeat 단절로 SUSPECTED·WARNING. 당시 배치는 결제 Pod였고 결제는 Ready 1개·TCP Timeout으로 UNKNOWN, 서비스 DOWN 0개 |
| [결제 중단](../evidence/dashboard/node-stop-overview-live-01/payment-impact.png) | 06:08:57.403 | Ready 0개와 TCP 오류가 3회 연속 관측돼 별도의 CRITICAL 가용성 사건이 열림. 판정은 워커 재기동 요청 전, 캡처는 요청 약 0.45초 후 |
| [복구](../evidence/dashboard/node-stop-overview-live-01/recovered.png) · [노드 복구 상세](../evidence/dashboard/node-stop-overview-live-01/recovered-detail.png) | 06:09:27.094 | 노드 3대 HEALTHY, 서비스 10개 UP, 열린 사건 0건. 노드와 결제 사건은 서로 다른 시각에 각각 원래 ID로 닫힘 |

| 대상 | 사건 ID | 발생 판정 | 복구 판정 |
|---|---|---|---|
| e5-worker-b | `31c26c11-9e74-4f55-8463-672776ef8d31` | 06:08:10.710. 마지막 Heartbeat 32207을 받은 뒤 20.262초 경과 | 06:09:23.562. 새 Agent 기동의 유효 Heartbeat 32243·32246 연속 수신 |
| paymentservice | `45208b3c-5557-43a3-aa6f-86e1efcc127b` | 06:08:55.071. 표본 94072·94080·94093에서 Ready 0개·TCP 오류 | 06:09:25.019. 표본 94142·94152에서 Ready 1개·TCP 성공 |

호스트는 VM 정지를 06:07:58.475에, 재기동 후 Running을 06:09:08.025에 확인했다. VM이 꺼져 있는 동안 다른 두 노드의 Heartbeat는 각각 11건과 12건 수신됐다. 대상 워커의 Node UID와 machine-id는 유지되고 OS boot ID가 바뀌었다. 결제 Pod는 같은 UID로 같은 노드에서 다시 Ready가 됐다. 결제로 향하는 두 TCP 경로 사건도 각각 복구됐다. 이 실행에서 서비스 복구는 독립 TCP 점검과 Ready로 확인했으며 주문 트랜잭션은 측정하지 않았다. [전원·배치와 서비스 상태 기록](../evidence/dashboard/node-stop-overview-live-01/cluster.json) · [Collector 원표본 대조](../evidence/dashboard/node-stop-overview-live-01/collector-check.json)

중지 화면의 현재 장애 카드는 더 최근에 열린 통신 경로 사건을 표시했다. 노드의 마지막 Heartbeat 시각과 당시 배치는 같은 화면의 **현재 장애 → 전체 보기**에서 확인했다. 1440×900에서 결제 행의 긴 UNKNOWN 배지가 판정 근거 첫 부분과 일부 겹쳤다. [노드 중지 시연 자료](../evidence/dashboard/node-stop-overview-live-01/)

**기본 화면 수정 후 재검증.** 같은 E5 실행에서 보관한 서비스 요약·결제 추이·사건 응답을 정상, 노드 중지, 결제 중단, 복구 순서로 새 화면에 재생했다. 노드 중지 장면에서는 최신 TCP 경로 사건이 열려 있는 동안에도 `e5-worker-b`의 SUSPECTED와 마지막 Heartbeat 수신 후 20.262초가 지났다는 근거가 보였다. 같은 화면에서 결제 행은 UNKNOWN과 ‘Ready 수와 점검 결과로 가용성 확인 불가’를 표시했다. 뒤이어 결제가 DOWN이 됐을 때도 노드 사건 ID는 유지됐고, 복구 장면에서는 열린 노드 단절 0건과 결제 UP을 확인했다. [노드 중지](../evidence/dashboard/e5-overview-layout-replay-01/stopped.png) · [결제 중단](../evidence/dashboard/e5-overview-layout-replay-01/payment-impact.png) · [복구](../evidence/dashboard/e5-overview-layout-replay-01/recovered.png)

1440×900, 브라우저 배율 100%에서 결제 UNKNOWN 배지 오른쪽 끝과 판정 근거 첫 글자 사이의 가로 거리를 측정했다. 기존 화면에서는 25.94px가 겹쳤고 수정 후에는 12.94px의 간격이 생겼다. 한 번 연 기본 화면에서 클릭과 스크롤 없이 네 장면의 서비스 10행, 추이 차트 4개, 현재 장애·최근 복구 카드를 확인했다. [재생 검증과 4개 화면](../evidence/dashboard/e5-overview-layout-replay-01/README.md) · [브라우저 측정값](../evidence/dashboard/e5-overview-layout-replay-01/replay.json)

## 장바구니 메모리 보완 전 30분 관측 · 3bfa46a

상품 조회 180회 중 54회가 HTTP 500이었고 11회는 모든 서비스가 UP인 시각과 겹쳤다. 10개 서비스의 가용성 슬롯 누락은 0/3,600, 세 노드의 최대 Heartbeat 수신 공백은 6.159초였다. 상품 요청과 장바구니 컨테이너 재시작, 판정 시각을 같은 창에서 대조했다. [결과표·그래프·원자료](../evidence/experiments/normal-30m-live-01/README.md)

## 상품 조회 카드 추가 후 30분 재검증 · e758702

기본 대시보드에서 서비스가 모두 UP으로 보였던 외부 HTTP 500 22건 중, 최신 상품 카드도 실패였던 경우는 19건이었다. 나머지 3건은 독립 probe의 직전 성공과 최근 5분 실패 이력을 표시했다. 외부 상품 요청 180건과 5초 주기 내부 상품 조회 360건을 기록했다. 실브라우저 검증 332회가 원표본과 일치했고, 포트포워딩 단절로 화면을 확인할 수 없던 갱신 28회도 기록했다. [결과표·정상과 실패 화면·L1/L2 해석](../evidence/experiments/product-30m-live-01/README.md)

두 30분 창은 E5 장바구니 메모리 한도가 128Mi일 때의 관측이다. 256Mi로 조정한 뒤에는 12분간 주문 25건, 15분간 독립 상품 조회 180건을 검증했다. [장바구니 변경 후 기록](../evidence/experiments/cart-recovery-live-01/README.md)

## E5 보존 정책 배포본의 장애 주입 없는 30분 상품 조회

11월 30일 13:12:50–13:42:50 KST에 Collector `service-retention-v1`, cartservice 256Mi로 상품 상세 요청 180/180회가 HTTP 200과 상품 ID 확인에 성공했다. 클러스터 내부 상품 probe도 360/360회 성공했다. 동시 요약 API는 180/180회, 완료 직전 Chrome 화면은 비교 가능한 179/179회 외부 결과와 일치했다. 첫 요청은 창 내 첫 화면을 읽기 전에 완료됐다. Chrome 갱신 360회 전체의 상품 표시를 DB 원자료로 검산했다.

서비스별 가용성 표본은 각각 360/360건, 세 노드의 유효 Heartbeat는 총 1,080/1,080건이었다. 최대 수신 간격은 서버 5.235초, 워커 A 5.071초, 워커 B 5.272초로 20초 단절 구간은 없었다. 서비스 Pod 자원 행은 모두 수집됐고 CPU·메모리·누적 네트워크 바이트에도 값이 있었다. RX·TX 속도는 각각 2,393/3,600행이 결측이었다. 관측 중 새 장애나 앱 Pod 재시작은 없었다. [서비스별 표·화면·검산 방법](../evidence/experiments/retention-product-30m-live-02/README.md)

## E5 Pod 네트워크 속도 결측 재검증

Agent는 약 5초마다 수집했고, 수정 전 E5에서 kubelet의 Pod 네트워크 원시 시각은 10~20초 간격으로 전진했다. 같은 길이의 정상 트래픽 5분씩을 비교하니 RX·TX 속도 결측이 각각 **398/600행(66.3%)에서 4/600행(0.7%)**으로 줄었다. 수정 후 196행은 새로 계산한 구간 평균이고 400행은 원래 구간을 다시 표시한 값이다. 남은 4행은 currencyservice에서 20초 신선도 만료 후 새 기준점을 확보하는 동안 발생했다. 각 창의 상품 요청 30회는 모두 성공했다. [kubelet·Agent·Collector 대조 및 화면](../evidence/experiments/network-interval-e5-01/README.md)

## 체크아웃 → 배송 장애와 결제 대조 경로

같은 체크아웃 Pod에서 배송에만 350ms 지연을 적용한 동안 네 차례의 5초 주기에 배송 연결은 350.78–352.82ms, 결제 연결은 0.47–2.44ms로 성공했다. 배송 차단 중 네 주기 모두 배송은 Timeout, 같은 주기의 결제는 성공(0.97–76.64ms)이었다. 5분 창의 수치는 매 순간의 상태와 다를 수 있다. 차단 해제 후 배송은 두 번 연속 정상 연결로 복구됐고 5분 창에는 앞선 Timeout 4건이 남았다. [정상·지연·차단·복구 화면과 원표본](../evidence/bonus/l2-multiroute-live-01/README.md)

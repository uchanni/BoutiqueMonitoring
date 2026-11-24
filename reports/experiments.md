# 장애 실험 결과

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

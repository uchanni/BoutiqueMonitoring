# 수집 담당 인계

동일한 전용 단일 노드 kind 클러스터에서 결제 복제 수를 1 → 0 → 1로 변경했다. 결제 Deployment의 조회 응답과 같은 시점의 checkout Deployment·EndpointSlice는 단계별 `*-k8s.json`에 있다. `*-checkout-control.json`은 각 시점에 실제 payment-probe Pod에서 checkoutservice:5050으로 새 TCP 연결이 성공한 결과다. `*-requests.json`의 요청 ID는 클라이언트가 X-Request-ID로 보낸 값이다.

세 시각의 결제 API 원문은 `normal-state.json`, `down-state.json`, `recovered-state.json`이다. `down-repeat-state.json`은 장애가 지속된 다음 주기에도 같은 열린 사건 ID를 반환했다. `timeline.jsonl`에는 원복을 포함한 kubectl 성공 응답 시각이 있고, `collector-rows.json`과 `agent-observations.jsonl`의 키를 대조하면 관측·수신 시각과 표본을 검산할 수 있다. 실행 구간에 고유 표본 29개가 쌍으로 일치했다.

- UTC 13:56:30.912751에 scale 0 성공, 13:56:50.026349에 DOWN 사건이 열렸다. 실행 02의 새 Agent에서 seq 5·6·7은 연속 세 주기의 Ready 0 + TCP error다.
- UTC 13:56:55.789598에 scale 1 성공, 13:57:15.021117에 같은 CRITICAL 사건이 닫혔다. seq 11·12는 연속 두 주기의 Ready 1 + TCP success다.
- 판정 직후 첫 checkout은 13:57:16.497800에 결제 포트 연결 거절로 HTTP 500을 반환했다. `recovered-first-requests.json`에 보존했다.
- cartservice는 UTC 13:57:32에 OOMKilled로 종료됐다. 이어진 대조 요청 중 홈페이지가 장바구니 포트 7070 연결 거절로 HTTP 500을 반환했다. `recovery-cartservice-pod.json`과 `recovered-attempt-*-requests.json`에 해당 구간이 있다. cartservice의 자동 재시작 후 새 주문이 UTC 13:58:50.942263에 완료됐다. 이 실행에서 확인한 첫 주문 성공은 결제 복구 판정 95.921146초 후다.
- 전용 결제 탐지기의 관측 범위와 새 주문의 결과를 각각 기록했다. DOWN·복구 시각은 결제 탐지 기준이며, 전체 앱의 주문 가능 시각은 실제 요청으로만 확인했다. 화면과 캡처 시각은 `evidence/dashboard/e2-payment-live-02/`에 있다.

실행 01의 미탐과 장바구니 사전 점검 기록은 별도 실행 폴더에 보존했다. 실행 02에서는 빈 EndpointSlice가 `endpoints: null`로 직렬화될 때 Ready 0으로 읽도록 수정한 이미지 `boutique-payment-agent:e2-empty-slice`를 사용했다. API 조회 예외나 Ready 조건 누락은 여전히 결측이다.

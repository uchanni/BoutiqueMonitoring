# 결제 경로의 TCP 연결 지연

같은 목적지에 대한 두 출발지의 연결 시간을 비교한다. 체크아웃 probe는 `boutique/checkoutservice` 앱과 Pod 네트워크를 공유한다. 대조 probe는 별도 Pod에서 같은 결제 Service의 50051 포트를 점검한다. 이 측정으로 알 수 있는 것은 새 TCP 연결에 걸린 시간이다. 실제 주문의 성공 여부와 전체 소요 시간은 주문 실행으로 별도 확인한다.

## 전송과 판정

`POST /api/v1/path-samples`로 5초마다 관측을 전송한다. `agent_id`, `boot_id`, `seq`는 재전송을 식별한다. `source_id`는 논리적 출발지, `source_pod_uid`는 실제 probe의 Pod다. `destination_id`, `port`, `method`는 각각 `paymentservice`, `50051`, `tcp_connect`다. `observed_at`은 Agent의 UTC 시각이며 Collector가 수신 시각을 추가한다.

연결 성공은 `result=success`와 밀리초 단위의 `latency_ms`로 기록한다. DNS 조회 시간을 제외하고, 새 TCP 연결에는 1초의 제한을 둔다. `timeout`, `error`, `unknown`인 표본에는 성공 지연값이 없다. 같은 출발지의 서로 다른 5초 주기에서 **250ms 초과 성공 3회**가 연속되면 지연 사건을 열고, **250ms 이하 성공 2회**가 연속되면 같은 사건을 닫는다. 대조 경로의 성공은 그 경로의 판정에만 사용한다.

## 조회와 화면

- `GET /api/v1/path-state`는 현재 경로별 판정과 지연 사건을 반환한다. 최근 15분 p95는 성공한 연결 시간으로 계산하며, Timeout은 별도의 횟수로 확인한다. DNS 오류 등으로 연결 시도 자체를 확인할 수 없는 unknown은 시도 분모에서 제외한다. 마지막 유효 표본이 15초 이상 오래되면 경로 상태는 UNKNOWN이다. 현재 지연과 p95는 서로 다른 시간 범위를 나타내므로 경로가 복구된 직후에도 p95에는 이전 지연이 반영될 수 있다.
- `GET /api/v1/path-history`는 출발지와 UTC 구간(`source_id`, `start`, `end`)별 원자료를 제공한다. 사건의 개방·복구 표본 ID로 같은 실행의 출발지, 연결 시간, 시각을 대조한다.
- 브라우저의 `/`에서 결제 서비스 상태와 두 경로 상태를 함께 확인한다. 결제 서비스의 가용성 판정은 기존 Ready 엔드포인트 수 및 결제 전용 probe 결과에 따른다. [결제 API](payment-api.md)

# 체크아웃에서 결제·배송으로 가는 두 경로의 독립 검증

2026-11-29 E5에서 실제 주문이 13:41:03.024 UTC에 완료됐다. checkout Pod에서 양방향 데이터가 오간 결제·배송 앱 소켓을 확인한 뒤 **배송 Service IP 10.43.43.219의 TCP 50051**에만 지연과 차단을 차례로 적용했다. 두 사건은 서로 다른 ID로 열렸고 각각 원복 후 같은 ID로 닫혔다. 다섯 장면 모두 같은 1440×900 Chrome 탭이다. [정상 주문 영수증](order.json) · [배포 해시·Pod UID](deployment.json) · [사전 기준](criteria.md)

| 화면 · 조회 UTC | 결제 경로 상태 · p95 | 결제 Timeout / 시도 | 배송 경로 상태 · p95 | 배송 Timeout / 시도 | 배송 서비스 요약 | 원자료 |
|---|---|---:|---|---:|---|---|
| [정상 13:41:19.927](normal.png) | NORMAL · 8.18 ms | 0/64 | NORMAL · 86.15 ms | 0/30 | UP | [API·화면 값](normal.json) |
| [350 ms 지연 13:41:49.930](delay.png) | NORMAL · 8.76 ms | 0/64 | WARN · 352.69 ms | 0/36 | WARN | [API·화면 값](delay.json) |
| [지연 해제 13:42:04.929](delay-recovered.png) | NORMAL · 8.76 ms | 0/64 | NORMAL · 352.69 ms | 0/39 | UP | [API·화면 값](delay-recovered.json) |
| [차단 13:42:24.929](blocked.png) | NORMAL · 76.64 ms | 0/64 | FAILED · 351.52 ms | 3/43 | WARN | [API·화면 값](blocked.json) |
| [차단 해제 13:42:39.928](recovered.png) | NORMAL · 76.77 ms | 0/64 | NORMAL · 351.52 ms | 4/46 | UP | [API·화면 값](recovered.json) |

집계 창은 장면마다 조회 시각 직전 300초다. 배송 probe는 이번 배포로 시작해 첫 화면의 분모가 30이었다. 복구 직후의 5분 p95와 Timeout에는 직전 장애 표본이 들어 있다. 독립 payment-probe에서 결제와 배송 모두 다섯 장면의 Ready 수가 1이고 TCP 연결이 성공했다. 배송 가용성 사건은 없었으며, 서비스 요약은 배송 경로에 열린 사건을 반영해 두 장면에서 WARN이었다. 배송 독립 점검은 각 그래프 조회 직후 별도로 조회한 서비스 요약의 원표본이며, 정확한 시각은 각 장면의 shipping.sample.observed_at 및 summary_at에 있다.

| 배송 사건 | 적용 UTC | 발생 UTC · 근거 표본 | 해제 UTC | 복구 UTC · 근거 표본 |
|---|---|---|---|---|
| 지연 WARNING · 05c402da-8460-4d09-b21c-a09def8663fe | 13:41:30.341 | 13:41:45.470 · 75756, 75759, 75762 | 13:41:51.471 | 13:42:00.077 · 75768, 75769 |
| 차단 CRITICAL · e62b1d8b-6efa-4c9f-8a57-77ae7726ce1e | 13:42:08.442 | 13:42:21.007 · 75777, 75780, 75783 | 13:42:25.676 | 13:42:35.026 · 75788, 75790 |

checkout Pod UID와 네트워크 네임스페이스 inode를 교차 확인했다. 지연 큐는 SYN 4패킷을 처리했고, 차단 큐는 SYN 4개와 나머지 1개를 버렸다. 두 번 모두 기존 noqueue로 돌아왔고 root 필터는 비었다. 검산기는 각 사건의 5초 슬롯 3개와 복구 슬롯 2개, 창 안의 두 목적지별 원표본 ID·성공 p95·Timeout·시도 수, PNG 해시와 표시 상태를 대조한다. 이번 한 실행에서 예상 배송 사건 2개 중 미탐 0개, 두 checkout 경로에서 추가로 열린 사건 0개였다. [지연 주입·해제](queue-e3.json) · [차단 주입·해제](queue-e4.json) · [독립 검산](independent-check.json)

주입 전 홈 요청이 HTTP 500을 반환했다. 당시 frontend 로그에는 cartservice:7070 연결 거부가 기록됐다. 정상 주문 완료 시점을 기준으로 실험을 시작했다. 차단 해제 후 추가 주문도 홈에서 HTTP 500으로 종료돼 주문 전체의 복구는 확인하지 못했다. 해당 시점에도 frontend 로그에 장바구니 연결 거부가 있었다. 위의 복구 판정은 checkout → shipping 경로를 대상으로 한다. [사전 상태 조회](preflight.jsonl) · [frontend의 cart 오류 시각](cart-errors.json)

## 재현

전용 E5와 두 경로 probe, multiroute Collector·UI, 결제·배송 수신 측 소켓 관측기를 배포한다. 두 터미널에서 같은 새 OUT 경로를 설정한다. STATE는 전용 E5 kubeconfig, lima, vms 디렉터리를 담은 경로다. COLLECTOR는 Collector의 로컬 주소, FRONTEND_PORT는 쇼핑몰 포워딩 포트다. 첫 터미널에서 다음을 실행한다.

```sh
mkdir -p "$OUT"
python3 -B deploy/normal_order.py --port "$FRONTEND_PORT" > "$OUT/order.json" &&
  node experiments/capture_multiroute.cjs --url "$COLLECTOR" --out "$OUT"
```

두 번째 터미널에서 정상 장면 후 지연, 지연 복구 후 차단을 진행한다. 각 주입은 장애 화면이 준비되면 바로 원복한다.

```sh
export LIMA_HOME="$STATE/vms"
for phase in e3 e4; do
  python3 -B experiments/run_overview_delay.py --kubeconfig "$STATE/kubeconfig" \
    --limactl "$STATE/lima/bin/limactl" --destination shippingservice \
    --experiment "$phase" --capture-dir "$OUT" || break
done
```

복구 캡처가 끝난 뒤 아래 명령으로 원자료를 검산한다. 저장된 이번 자료를 검산할 때는 OUT에 이 디렉터리를 지정한다.

```sh
python3 -B experiments/verify_multiroute.py "$OUT"
```

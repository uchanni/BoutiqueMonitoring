# 보너스 L2 · 체크아웃에서 결제로 가는 연결 품질

이 실험에서는 실제 앱 Pod의 TCP 소켓을 관찰해 확인한 `checkoutservice → paymentservice` 방향선에 같은 경로의 능동 TCP 점검 결과를 표시한다. 조회 창은 5분이다. 새 TCP 연결의 성공 소요 시간으로 p95를 계산하고, Timeout의 분모는 실제 연결 시도 수로 정한다. 결제의 UP은 별도 Pod의 가용성 점검 및 Ready 엔드포인트 수로 확인한다. 품질 표본이 없는 다른 앱 경로는 미측정으로 표시한다.

## E3 지연과 E4 차단 · 2026-11-26

E5의 k3s 클러스터에서 각 실험 직전 수동 주문이 완료됐고, 그 주문을 포함한 5분 창에서 14개 앱 경로가 표시됐다. 아래 여섯 장면은 1440×900 Chrome에서 각 실험마다 한 탭으로 촬영했다. 모든 시각은 UTC다. [E3 주문 영수증](e3/order.json) · [E4 주문 영수증](e4/order.json)

| 장면 | 조회 시각 | 체크아웃 → 결제 화살표 | 5분 p95 | Timeout / 시도 | 독립 결제 경로의 최신 연결 | 결제 |
|---|---|---|---:|---:|---:|---|
| [E3 정상](e3/normal.png) | 10:18:03.208 | 초록 실선 · 정상 | 7.34 ms | 0 / 59 | 0.50 ms | UP |
| [350 ms 지연](e3/delay.png) | 10:18:18.208 | 주황 실선 · 지연 | 351.29 ms | 0 / 59 | 0.78 ms | UP |
| [지연 해제 후 복구](e3/recovered.png) | 10:18:33.208 | 초록 실선 · 정상 | 351.29 ms | 0 / 59 | 2.62 ms | UP |
| [E4 정상](e4/normal.png) | 10:19:13.496 | 초록 실선 · 정상 | 351.29 ms | 0 / 59 | 1.69 ms | UP |
| [체크아웃 → 결제 차단](e4/blocked.png) | 10:19:33.498 | 빨간 점선 · 실패 | 351.29 ms | 4 / 59 | 1.10 ms | UP |
| [차단 해제 후 복구](e4/recovered.png) | 10:19:43.497 | 초록 실선 · 정상 | 351.29 ms | 4 / 59 | 1.08 ms | UP |

**E3.** 10:18:03.520에 지연을 적용한 뒤 체크아웃의 연속 3개 연결이 351.79, 352.41, 351.29 ms로 측정됐다. 10:18:15.375에 사건 `8b8d3a26-e67f-4e03-9a9b-d87f1ebe13c6`이 열렸다. 10:18:18.650에 지연을 해제하고 2.06, 2.89 ms로 연속 성공하자 10:18:25.027에 같은 사건이 닫혔다. 지연 판정까지 11.85초, 해제 후 복구 판정까지 6.38초였다. [E3 원자료·화면 값·사건 ID](e3/capture.json) · [주입·원복 시각과 대상](e3/queue.json)

**E4.** 10:19:13.727에 체크아웃에서 결제 포트로 나가는 연결을 차단했다. Timeout 3회 연속으로 10:19:26.015에 사건 `ccbe8e94-4ea3-4e29-aeaa-7a9b5c138d90`이 열렸다. 촬영 시점의 5분 합계는 네 번째 Timeout을 포함해 4/59였다. 같은 화면의 독립 가용성 점검은 Ready 1, TCP 성공을 보고했다. 10:19:33.911에 차단을 해제하고 0.51, 1.34 ms로 연속 성공하자 10:19:40.019에 같은 사건이 닫혔다. 차단 판정까지 12.29초, 해제 후 복구 판정까지 6.11초였다. [E4 원자료·화면 값·사건 ID](e4/capture.json) · [차단 대상과 원복](e4/queue.json)

현재 경로 상태는 최근 연속 표본으로 판정한다. p95와 Timeout 건수는 직전 5분을 요약한다. E3 직후에 E4를 진행했으므로 E4 정상 화면의 p95에도 E3 지연이 남아 있고, E4 복구 직후에도 이전 Timeout 4건이 남았다. 10:19:55 UTC에 원복 후 사용자 주문도 HTTP 200으로 완료됐다. [복구 후 주문 영수증](e4/post-recovery-order.json)

각 장애를 1회씩 주입해 해당 경로에서 기대한 사건과 같은 ID의 복구를 모두 확인했다. 두 실험의 기준 장면에서는 해당 경로의 열린 사건이 0건이었다. E3 준비 중에는 cartservice의 메모리 부족 재시작과 함께 홈 요청 두 번이 HTTP 500으로 종료됐다. 해당 요청들은 checkout에 도달하기 전에 끝났다. cartservice가 Ready로 돌아오고 주문이 성공한 시점부터 위 측정을 시작했다.

## 화면과 원자료 검산

저장소 루트에서 아래 두 명령을 실행한다. 저장된 증거만 검산할 때는 클러스터가 필요하지 않다.

```sh
node experiments/capture_topology_quality.cjs --verify evidence/bonus/l2-live-01/e3
node experiments/capture_topology_quality.cjs --verify evidence/bonus/l2-live-01/e4
```

각 장면의 조회 종료 시각에 맞춰 토폴로지 집계와 원자료를 조회한다. 종료 시각까지 Collector에 도착했고 최근 5분 동안 관측된 표본만 포함한다. 소켓 표본에서 방향별 건수를, 체크아웃 probe 원자료에서 성공 지연의 nearest-rank p95와 Timeout/전체 시도를 다시 계산한다. 경로 이력 API에서 읽은 동일 시각의 ID 목록도 대조한다. 사건을 연 표본 3개 및 복구한 표본 2개는 동일 probe의 연속된 5초 주기인지 검사한다. 독립 대조 경로의 마지막 성공과 별도 가용성 표본의 Ready 수를 보존한다. 마지막으로 실제 브라우저의 SVG 선 색·점선·라벨, 화살표 방향, 표시된 수치, PNG 해시를 대조한다.

## 시연 재현

먼저 [L1 관측기 설치](../../../deploy/topology/README.md)와 [E5 실험 환경 배포](../../../deploy/e5/README.md)를 마치고 checkout과 독립 probe가 결제 50051 포트의 정상 표본을 보내는지 확인한다. 프로젝트 루트에서 `npm ci`를 실행한다. 아래 `COLLECTOR`는 포트포워딩한 Collector의 HTTP 주소, `FRONTEND_PORT`는 쇼핑몰의 로컬 포트다. `OUT`에 새 디렉터리 경로를 지정한다.

```sh
mkdir -p "$OUT"
python3 deploy/normal_order.py --port "$FRONTEND_PORT" > "$OUT/order-e3.json"
node experiments/capture_topology_quality.cjs --url "$COLLECTOR" --experiment e3 --out "$OUT/e3"
cp "$OUT/order-e3.json" "$OUT/e3/order.json"
```

화면 촬영과 같은 시간에 전용 실험 환경에서 기존 [E3·E4 운영 절차](../../../experiments/run_overview_delay.py)를 실행한다. 운영 스크립트에 같은 `--experiment`와 `--capture-dir "$OUT/e3"`를 전달한다. `normal.png`가 준비되면 주입하고, `delay.png`를 촬영한 뒤 해제한다. 같은 탭에서 `recovered.png`까지 촬영되면 E3가 끝난다. E4도 정상 주문 후 새 디렉터리 `$OUT/e4`에 `--experiment e4`로 재현한다. E4에서 원복을 알리는 장면은 `blocked.png`다.

예를 들어 E5 배포 셸에서 `E5_STATE`와 같은 `OUT`을 설정하고 다음을 실행한다.

```sh
LIMA_HOME="$E5_STATE/vms" python3 -B experiments/run_overview_delay.py \
  --kubeconfig "$E5_STATE/kubeconfig" --limactl "$E5_STATE/lima/bin/limactl" \
  --experiment e3 --capture-dir "$OUT/e3"
```

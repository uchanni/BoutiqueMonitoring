# E5 cartservice HTTP 500 복구

2026년 11월 29일 E5 실측이다. 아래 시각은 UTC이며 한국 시각은 9시간을 더한다.

**보완 후 12분간 서로 다른 세션 25개에서 상품 조회 → 장바구니 → 주문 확인번호 발급이 25/25회 성공했다.** 홈·상품·장바구니·주문 응답 100개에서 HTTP 500은 0건이었다. 같은 배포의 15분간 독립 상품 점검도 180/180회 HTTP 200 및 본문 확인에 성공했고, 장바구니 가용성 표본 180/180회가 Ready 및 TCP 연결 성공이었다. 같은 컨테이너를 61회 읽은 결과 재시작과 OOM 종료는 0회, 메모리 최고치는 **158.4Mi**였다. 이 결과는 E5에서 관측한 부하와 시간 구간에 해당한다. [사용자 여정 검산](journey-check.json) · [15분 원표본](collector-window.json) · [종료 시점 상태](post-change.json)

## 배송 경로 원복 직후의 원인

| 시각 | 관측 |
|---|---|
| 13:42:25.676 | 체크아웃→배송 차단을 해제하고 네트워크 설정을 원복했다. [주입·원복 기록](../../bonus/l2-multiroute-live-01/queue-e4.json) |
| 13:42:39.928 | 화면에서 배송과 결제 TCP 경로가 모두 정상으로 나타났다. [복구 시점의 경로·원표본](../../bonus/l2-multiroute-live-01/recovered.json) |
| 13:42:49 | e5-server 커널이 cartservice 컨테이너의 메모리 사용량과 한도를 모두 131072KiB로 기록했다. 해당 Pod의 cgroup에서 `CONSTRAINT_MEMCG`가 발생했고 OOM killer가 cartservice 프로세스를 종료했다. [커널 원문](l2-oom.log) |
| 13:42:50.037 | frontend가 상품 페이지를 구성하면서 cartservice의 7070 포트에 연결하다 거부됐다. [frontend 로그](../../bonus/l2-multiroute-live-01/cart-errors.json) |

보완 전 동일한 연결 거부로 상품 조회가 HTTP 500을 반환했다. 기존 cartservice 서버의 Kubernetes 종료 사유는 `OOMKilled`였고 종료 코드는 137이었다. 변경 전 관측 시 Redis는 Ready 상태에서 재시작 0회였고 e5-server의 MemoryPressure는 False였다. [상품 오류](initial-http.txt) · [변경 전 Pod·리소스·가용 엔드포인트](pre-change.json)

## 변경

E5 전용 오버레이에서 `cartservice/server`의 메모리 요청량을 64Mi에서 128Mi로, 한도를 128Mi에서 256Mi로 올렸다. CPU 설정, Online Boutique 앱 이미지와 코드, Redis 및 배송 경로 설정은 그대로다. 롤아웃 시 스케줄러가 새 Pod를 e5-worker-a에 배치했다. 따라서 전후 성능 수치에는 배치 변경의 영향도 있을 수 있다. [E5 패치](../../../deploy/e5/workloads/cartservice-memory.patch.yaml) · [적용 방법](../../../deploy/e5/README.md#장바구니-컨테이너-메모리)

## 검증 방법

사용자 여정에서는 매번 새 쿠키 세션으로 상품을 읽고, 동일한 세션으로 장바구니에 담고 주문을 완료했다. HTTP 상태와 함께 상품명, SKU, 수량, 주문 완료 문구 및 고유 확인번호를 검증했다. 세션은 해시로 기록했다. [주문별 검증과 재현 절차](journey.md) · [각 세션의 요청·응답 결과](orders.jsonl)

별도로 15초마다 E5 노드의 실제 cartservice 서버 cgroup에서 `memory.current`, `memory.peak`, `memory.max`, `memory.events`를 읽고 Kubernetes의 Pod UID·컨테이너 ID·재시작 횟수와 대조했다. 메모리는 바이트 단위이고 `memory.peak`는 해당 컨테이너 기동 이후의 최고치다. 같은 시각 구간의 독립 상품 probe 및 cartservice 가용성 원표본은 Collector의 SQLite를 읽기 전용으로 조회했다. [cgroup 기록](cgroup.jsonl) · [Collector 원표본](collector-window.json)

같은 E5 클러스터에서 별도의 새 파일에 메모리 기록을 수집할 수 있다.

```sh
python3 -B experiments/observe_cart_memory.py --kubeconfig "$KUBECONFIG" \
  --limactl "$E5_STATE/lima/bin/limactl" --lima-home "$E5_STATE/vms" --out /tmp/cart-memory-new.jsonl
```

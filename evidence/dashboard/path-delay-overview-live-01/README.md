# E3 체크아웃 → 결제 TCP 지연의 기본 화면

2026-11-26 전용 E5 클러스터에서 `checkoutservice → paymentservice:50051 (TCP)`에 350ms 지연을 적용한 한 차례의 실험이다. 브라우저는 1440×900 기본 화면에서 checkoutservice 추이와 전체 사건 피드를 유지했다. 문서 로드는 1회였다. 주입·해제는 통합 담당이 수행했고, 캡처 도구는 조회만 했다. [주입 대상·큐 통계·원복 기록](queue.json)

| 화면 | 캡처 UTC | 대상 TCP 연결 (ms) | 대조 TCP 연결 (ms) | UP / WARN / DOWN / UNKNOWN |
|---|---|---:|---:|---|
| [정상](normal.png) | 05:48:49.988 | 1.742 | 1.768 | 10 / 0 / 0 / 0 |
| [지연](delay.png) | 05:49:34.611 | 352.328 | 1.907 | 8 / 2 / 0 / 0 |
| [복구](recovered.png) | 05:49:44.450 | 0.841 | 0.569 | 10 / 0 / 0 / 0 |

전체 사건 패널에 경로, 임계값, 실제 지연이 함께 표시됐다. 사건 ID `8902ce53-fd00-488d-b559-901c03787e8f`는 05:49:30.352224 UTC에 WARNING으로 열리고 05:49:40.001540 UTC에 같은 ID로 복구됐다. 발생 근거는 서로 다른 연속 5초 주기의 성공 지연 **351.375, 353.330, 352.328ms**로 모두 250ms를 넘었다. 복구 근거는 성공 지연 **0.393, 0.841ms**로 모두 250ms 이하였다. [발생 표본 ID](delay-detail.png) · [발생·복구 표본 ID](recovered-detail.png)

지연 장면의 checkoutservice 추이 차트에 표시된 **최근 1분 성공 p95 16.44ms**는 payment-probe에서 checkoutservice의 5050 포트로 보낸 독립 점검 통계다. 사건 표본은 checkoutservice Pod에서 결제의 50051 포트로 새 TCP 연결을 맺으며 측정했다. 같은 결제 포트를 점검한 대조 출발지 payment-probe의 이력 11건은 모두 성공했고 최대 1.907ms였다. 세 장면의 결제 가용성 API는 모두 UP이었다. 요약의 두 WARN은 이 경로의 출발지와 목적지에 표시됐다. [API 응답·두 경로 이력·화면 대조값·이미지 해시](capture.json)

Collector SQLite의 사건 ID·시각, 대상의 발생 3건·복구 2건과 같은 5초 주기의 대조 표본 5건을 API 이력과 대조했다. SQLite 조회 구간(05:48:49.988–05:50:11.131 UTC)에서 다른 신규 사건은 0건이었다. 주입 전후의 루트 qdisc는 모두 `noqueue`였으며 원복 후 루트 필터는 비어 있었다. [Collector SQLite 대조 자료](collector-check.json) · [큐 원복 기록](queue.json)

저장된 화면과 경로 원표본, SQLite 대조 자료, 큐 원복을 오프라인에서 검산하는 명령이다.

```sh
python3 experiments/verify_path_delay_overview.py evidence/dashboard/path-delay-overview-live-01
```

새 실험을 재현할 때는 저장소 루트에서 두 터미널을 사용한다. 첫 번째 터미널에서 새 경로를 지정해 브라우저 캡처를 시작한다. 정상·지연 PNG는 해당 장면의 증거 저장이 끝나면 공개된다. 정상 이후 신규 지연 사건을 최대 15분 기다린다.

```sh
node experiments/capture_path_delay_overview.cjs --url http://127.0.0.1:13894 --out evidence/dashboard/path-delay-overview-live-02
```

두 번째 터미널에서 같은 새 경로를 지정해 실험 전용 E5의 지연 주입·원복 러너를 실행한다. 이 러너는 `normal.png`를 확인하고 지연을 적용한 뒤 `delay.png`를 확인하면 원복한다.

```sh
LIMA_HOME=/private/tmp/boutique-e5/vms python3 -B experiments/run_overview_delay.py \
  --limactl /private/tmp/boutique-e5/lima/bin/limactl \
  --kubeconfig /private/tmp/boutique-e5/kubeconfig \
  --capture-dir evidence/dashboard/path-delay-overview-live-02
```

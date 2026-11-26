# E4 체크아웃 → 결제 TCP 경로 차단

2026-11-26 전용 E5 클러스터의 checkoutservice Pod에서 결제 Service의 50051 포트로 가는 TCP를 한 번 차단하고 원복했다. 통합 담당이 큐를 조작했고 브라우저 담당은 같은 1440×900 탭에서 전체 사건 피드와 checkoutservice 추이를 읽었다. 문서 로드는 1회였다. [큐 설정·대상·원복](queue.json)

| 화면 | 캡처 UTC | 대상 경로 상태 / 실측 | 대조 경로 성공 지연 | UP / WARN / DOWN / UNKNOWN |
|---|---|---|---|---|
| [정상](normal.png) | 05:59:14.961 | NORMAL / 1.169ms | 0.637ms | 10 / 0 / 0 / 0 |
| [차단](blocked.png) | 05:59:49.524 | FAILED / timeout | 1.385ms | 8 / 2 / 0 / 0 |
| [복구](recovered.png) | 05:59:59.749 | NORMAL / 1.008ms | 0.542ms | 10 / 0 / 0 / 0 |

기본 화면의 전체 사건 패널에 `checkoutservice → paymentservice:50051 (TCP)`와 `CRITICAL`, 실패 기준 및 실제 timeout 3회가 표시됐다. Collector에서 `path-failure-v1` 사건 `ef728f00-3685-473e-8c17-5f9b3fefa55a`이 05:59:45.995125 UTC에 열렸다. 원복 후 05:59:55.014789 UTC에 같은 ID가 복구됐고, 열린 목록에서 사라져 최근 복구 목록에 한 번 나타났다.

| 단계 | 서로 다른 연속 5초 주기의 대상 표본 ID | 판정에 사용된 실측 |
|---|---|---|
| [발생 상세](blocked-detail.png) | 21268, 21270, 21272 | timeout 3회, 각 성공 지연값은 null |
| [복구 상세](recovered-detail.png) | 21273, 21275 | TCP 성공 0.395ms, 1.008ms (기준 250ms 이하) |

차단 장면에서 checkoutservice와 paymentservice 행은 이 경로의 영향으로 WARN, 전체 DOWN은 0개였다. 별도 `payment-probe → paymentservice:50051` 대조 경로의 이력 9건은 모두 성공했고 최대 7.318ms였다. 결제 가용성 API는 세 장면 모두 UP, 서비스 중단 필터의 열린 사건은 0건, 최근 복구 건수는 4건으로 유지됐다. 차트의 최근 1분 성공 p95 3.313ms는 독립 probe가 checkoutservice:5050을 점검한 결과다. [브라우저 응답·좌표·원표본·이미지 해시](capture.json)

05:59:14.961–06:00:16.079 UTC의 Collector SQLite 기록과 사건 ID·시각 및 대상 5건을 대조했다. 같은 슬롯의 대조 경로 표본 5건은 모두 성공했고, 별도로 저장된 결제 가용성 표본 5건도 모두 Ready 1개·성공이었다. 조회 구간 중 다른 신규 사건은 0건이었다. 큐는 원래 `noqueue`로 돌아왔고 루트 필터는 비어 있었다. [SQLite 대조 자료](collector-check.json)

저장소 루트에서 아래 명령으로 세 화면과 두 상세 이미지, 발생·복구 원표본, 대조군과 큐 원복을 오프라인에서 검산한다. 새 실험을 위한 두 터미널 명령은 [E4 실험 안내](../../../experiments/README.md#e4-기본-화면-시연)에 있다.

```sh
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-failure-overview-live-01
```

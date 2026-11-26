# 실제 결제 중단·복구의 기본 화면

2026-11-26 전용 E5 클러스터에서 `boutique/paymentservice`의 복제 수를 한 번 1→0→1로 변경했다. 1440×900 기본 화면에서 결제 추이와 전체 사건 피드를 선택한 같은 탭을 유지했다. 문서 로드는 1회였다.

| 화면 | 브라우저 캡처 (UTC) | 결제 상태 | 전체 열린 사건 / 최근 7일 복구 |
|---|---|---|---|
| [정상](normal.png) | 05:36:04.543 | UP | 0 / 33 |
| [중단](down.png) | 05:36:24.517 | DOWN | 3 / 33 |
| [복구](recovered.png) | 05:36:49.601 | UP | 0 / 36 |

결제 사건 `b96293ea-4daf-4757-8d02-8e48878332a6`은 Collector 시각 05:36:20.065342 UTC에 CRITICAL로 열렸다. 05:36:45.009329 UTC에 같은 ID로 닫혔으며, 열린 목록에서 사라지고 최근 복구 목록에 한 번 표시됐다. 두 장면 모두 전체 피드 첫 항목이 결제였다. 중단 시 함께 열린 두 건은 checkoutservice 및 payment-probe에서 결제로 가는 TCP 경로 사건이다.

| 판정 | 지정 출발지 payment-probe의 연속 표본 ID | Ready 수 / 결과 |
|---|---|---|
| 발생 | 90166, 90175, 90187 | 0 / timeout, 0 / error, 0 / error |
| 복구 | 90227, 90235 | 1 / success, 1 / success |

호스트 기준 중단 요청은 05:36:04.661 UTC에 완료됐다. DOWN 화면 캡처 직후 05:36:24.555 UTC에 복원을 요청했고 05:36:36.338 UTC에 rollout 성공을 확인했다. 전후 Deployment UID는 `052e5c09-8578-4ad0-a1b3-fe2df65d423d`로 같았고 최종 desired·ready·available은 모두 1이었다. 사건 시각은 Collector, 조작과 캡처 시각은 브라우저 호스트 시계에서 기록했다. [원 응답·DOM·복제 수·표본·이미지 해시](capture.json)

```sh
python3 experiments/verify_payment_incident.py evidence/dashboard/payment-incident-live-01
```

위 명령은 저장 자료를 오프라인으로 검산한다. 새 실험의 실행 인자와 피드 선택은 [실험 재현 안내](../../../experiments/README.md#결제-중단복구의-실제-화면)에 있다.

# 10개 서비스 요약 독립 검증

2026-11-26 01:47 KST, `summary-v1` Agent와 Collector가 배포된 전용 다중 VM 클러스터 `e5-boutique`에서 요약을 두 번 조회했다. **두 응답 모두 UP 10, WARN 0, DOWN 0, UNKNOWN 0**이었다. 배포 직후 통합 담당이 보존한 응답에서는 기존 결제만 UP이었다. 나머지 9개 서비스는 첫 표본이 들어오기 전까지 `sample=null`, UNKNOWN으로 표시됐다. [배포 직후 응답](rollout-summary.json) · [첫 조회](summary-1.json) · [두 번째 조회](summary-2.json)

두 조회의 생성 시각은 UTC 16:47:21.660811과 16:47:32.716405였다. 각 서비스의 관측 시각은 16:47:20.004에서 16:47:30.009로 전진했다. 10개 모두 Ready 엔드포인트 한 개와 성공 표본을 기록했다. 지정 출발지는 e5-worker-a의 payment-probe Pod이며, frontend는 HTTP GET `/_healthz`, 나머지는 각 Service 포트에 TCP로 연결한다. 다음 표는 두 번째 조회를 기준으로 한다. [실제 Service 포트·Pod UID·이미지](deployment.json) · [Agent 전송 로그](agent-deliveries.jsonl)

| 서비스 | 방식·포트 | Agent seq 1차 → 2차 | 2차 표본 ID | 최근 지연(ms) | 15분 p95(ms) | 15분 성공/시도 |
|---|---|---:|---:|---:|---:|---:|
| frontend | HTTP 80 | 81 → 101 | 1596 | 7.943 | 9.519 | 11/11 |
| productcatalogservice | TCP 3550 | 82 → 102 | 1590 | 1.959 | 6.852 | 11/11 |
| recommendationservice | TCP 8080 | 83 → 103 | 1594 | 2.295 | 5.413 | 11/11 |
| adservice | TCP 9555 | 84 → 104 | 1595 | 2.516 | 5.304 | 11/11 |
| cartservice | TCP 7070 | 85 → 105 | 1592 | 1.933 | 5.222 | 11/11 |
| currencyservice | TCP 7000 | 86 → 106 | 1593 | 2.085 | 5.524 | 11/11 |
| checkoutservice | TCP 5050 | 87 → 107 | 1598 | 1.797 | 5.018 | 11/11 |
| paymentservice | TCP 50051 | 88 → 108 | 1591 | 2.145 | 2.631 | 178/178 |
| shippingservice | TCP 50051 | 89 → 109 | 1599 | 2.417 | 5.115 | 11/11 |
| emailservice | TCP 5000 | 90 → 110 | 1597 | 1.961 | 4.993 | 11/11 |

두 시점의 표본 20건을 서비스별 상세 조회 및 Agent 로그의 `agent_id, boot_id, seq`와 대조했다. 결제는 기존 SQLite `samples`, 나머지 아홉 서비스는 `service_samples`에서 원자료를 읽었다. 각 응답의 15분 창과 지정 출발지로 성공·오류·시간 초과 건수, 오류율, 성공 지연의 최근접 순위 p95를 재계산해 20개 집계와 일치함을 확인했다. 결제 178회에는 기존 수집 이력이 포함된다. 새 9개 서비스의 시도 수는 배포 후 이력만 반영한다. [표본 상세 조회 20건](sample-details.json) · [통계 원자료](stats-inputs.json) · [독립 검산](independent-check.json)

기존 E5 노드 사건 `1d764b91-e827-4132-b8e1-4ca7783db8d6`의 ID·개방·복구 시각·영향 Pod·복구 근거 표본이 유지됐다. 같은 실험에서 발생한 결제 사건 `131f6106-332b-46e1-932e-31314ddba926`도 원래 ID·시각·심각도로 기존 payment-state API에 남았다. [배포 후 노드 API](node-state.json) · [배포 후 결제 API](payment-state.json) · [E5 당시 검산](../e5-live-01/independent-check.json)

실환경에서는 정상 관측과 배포 직후 결측 상태를 확인했다. 중복·충돌, 서비스 간 순번 충돌, 15초 신선도 경계, 실패 3회/복구 2회, 표본 결측, CPU·경로 WARN과 15분 통계 경계는 임시 SQLite DB를 쓰는 독립 수용 시험으로 재현했다. TCP 연결 성공은 해당 포트의 연결 가용성에 대한 근거다. [독립 수용 시험](../../../experiments/test_service_summary_contract.py)

저장소 루트에서 다음 명령으로 실측 원자료를 오프라인 검산하고, Collector 테스트 의존성이 설치된 Python으로 합성 시험을 실행할 수 있다.

```sh
python3 -B experiments/verify_service_summary.py evidence/experiments/service-summary-live-01
python3 -B -m unittest experiments.test_service_summary_contract
```

**버전 범위.** 이 디렉터리의 두 스냅샷은 최초 배포본 `summary-v1`에서 수집했다. 실측 후 비교에서 Agent 파일 3개가 당시 작업 트리와 일치했다. Collector는 비교한 파일 7개 중 `src/collector/services.py`와 `src/detection/payment.py`가 이후 수정본과 달랐다. 표의 수치와 오프라인 검산은 여기에 보존한 V1 원자료에 해당한다. 독립 수용 시험은 8개이며, Agent·Collector의 관련 회귀 시험을 포함한 로컬 실행에서는 총 34개가 통과했다. [실측·작업 트리 해시](source-hashes.json)


## 최종 배포본 재검증

Collector를 `summary-v2`로 교체한 후 2026-11-26 01:52:29, 01:52:40 KST에 다시 조회했다. 두 응답 모두 10개 서비스가 UP이었다. 표본 20건이 Agent 로그 및 상세 조회와 일치했고, 최근 15분 집계 20개와 기존 결제·E5 노드 사건도 다시 검증했다. 배포된 Collector의 관련 소스 8개는 제출 코드와 SHA-256 값이 일치했다. [최종 이미지와 Pod 배치](final/deployment.json) · [최종 응답](final/summary-2.json) · [독립 검산](final/independent-check.json) · [소스 해시](final/collector.sha256)

```sh
python3 -B experiments/verify_service_summary.py evidence/experiments/service-summary-live-01/final
```

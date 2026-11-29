# 중앙 저장·탐지 최종 점검

검토 커밋은 `776b447ab9788e5a2143de9a1b1ff5df2cae1676`이다. 아래 1·2번은 임시 SQLite와 FastAPI TestClient에 합성 입력을 POST한 결과다. 요청 본문, 사건 ID, 조회 시각, API 응답을 함께 보관했다. 3번은 기존 E5 실측 기록을 대조한 결과다. 배점은 영향을 받을 수 있는 항목의 총점이며 감점 추정치는 산출하지 않았다. [채점 기준](../../../PRD.md) · [요청과 실제 응답 JSON](collector-review.json)

## 1. 교체된 Pod의 CPU 사건이 현재 장애에 남는다

**영향 범위는 장애 탐지 25점과 기본 대시보드 10점이다.** 같은 노드에서 5초마다 유효한 Heartbeat와 스냅샷을 보냈다. frontend의 `original` Pod에는 0.2코어 한도에서 0.16코어(80%)를 세 번 측정했다. 이어 최신 스냅샷에서 해당 UID를 제거하고 `replacement` Pod의 0.01코어(5%)를 세 번 측정했다.

`/api/v1/cpu-state`의 현재 컨테이너는 `replacement / NORMAL` 하나였다. 같은 시각 `/api/v1/incidents?kind=cpu`에는 `open_count=1`, 대상 `frontend · original/server`, `recovery=null`이 반환됐다. 이전 UID의 이력을 유지하는 것은 타당하다. 다만 현재 장애 목록에서는 대상 소멸과 계속되는 과부하를 구별할 수 없다. 복구 판정은 동일 UID·컨테이너 기동의 새 측정을 요구하므로 사라진 인스턴스는 이 경로로 종료할 수 없다. [인스턴스별 탐지, cpu.py 72행](../../../src/detection/cpu.py) · [열린 사건 조회, incidents.py 230행](../../../src/collector/incidents.py)

## 2. 결제 외 서비스의 열린 사건에서 7일 후 발생 근거가 사라진다

**영향 범위는 Collector와 저장 20점, 장애 탐지 25점이다.** 지정 출발지에서 cartservice의 Ready 0개와 Timeout을 5초 간격으로 세 번 전송했다. 발생 표본은 `[1, 2, 3]`이었다. 복구 입력 없이 마지막 조회에서 7일 1초를 진행하고 동일 DB로 Collector를 다시 열어 시작 시 보존 처리를 실행했다.

가용성 사건 ID는 같았지만 발생 근거 응답은 `sample_ids=[1, 3]`, ‘근거 표본 0/3건 확인, 나머지 원자료 결측’으로 바뀌었다. 원래 표본 1·2·3의 상세 조회는 모두 HTTP 404였다. 남은 두 숫자는 사건 행의 참조다. 결제를 제외한 아홉 서비스는 같은 정리 코드를 사용하므로 장기 미복구 사건의 발생 판정을 원자료로 검산할 수 없다. [결제 근거 보호 및 나머지 서비스 정리, services.py 97–120행](../../../src/collector/services.py)

## 3. 보고서의 ‘최종 배포본’이 제출 커밋과 다르다

**영향 범위는 검증과 결과 분석 25점이다.** 보고서 294행의 ‘최종 배포본에서 장애 주입 없는 30분 관측’이 가리키는 실행은 커밋 `3bfa46a`, cartservice 메모리 한도 128Mi에서 수행됐다. 제출 커밋의 E5 오버레이는 한도가 256Mi다. 이 설정에서 확인된 실측은 720.198초 동안 서로 다른 세션의 주문 25/25건 성공과 별도 15분간 독립 상품 점검 180/180건 성공이다. 제출 설정의 30분 성능을 해석할 때에는 측정 버전과 관측 길이를 구별해야 한다. [결과 보고서](https://github.com/uchanni/DistributedProcessing-Final/blob/776b447/reports/experiments.md#최종-배포본에서-장애-주입-없는-30분-관측) · [128Mi 실행 기록](../normal-30m-live-01/README.md) · [256Mi 실행 기록](../cart-recovery-live-01/README.md) · [주문별 검산](../cart-recovery-live-01/journey-check.json)

## 검증 범위와 재현

검토 커밋의 임시 복사본에서 Collector 65개, Agent 35개, 독립 계약·분석 19개로 **119개 테스트가 통과**했다. 저장된 E1·E3·E4·E5 실험 검산, E2 결제 사건 화면 검산, 최종 장바구니 복구 검산도 통과했다. 필수 제출물의 저장소 내부 링크 점검 결과는 별도 기록에 있다. [실험 검산 절차](../../../experiments/README.md) · [링크 검사 결과](submission-links.json)

아래 반례는 수정 전 기록이다. CPU 사건의 후속 결과는 [Pod 교체 실측](../cpu-pod-replacement-live-01/README.md)에, 서비스 원표본 보존 결과는 [7일 경계 재현](../service-retention-synthetic-01/README.md)에 있다. 다음 명령은 이 점검과 재현 스크립트가 함께 보존된 커밋 `4f73cf9`의 저장소 루트에서 Collector 테스트 의존성이 설치된 Python으로 실행한다. 마지막 명령은 새 임시 DB에서 1·2번을 확인하고 결과를 표준 출력으로 내보낸다. 실행마다 사건 UUID는 달라진다. [재현 스크립트](reproduce_collector_review.py)

```sh
python -B -m unittest discover -s src/collector -q
python -B -m unittest discover -s src/agent -q
python -B -m unittest discover -s experiments -p 'test_*.py' -q
PYTHONPATH=. python -B evidence/experiments/readme-final-01/reproduce_collector_review.py
```

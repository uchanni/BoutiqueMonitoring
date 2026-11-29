# 7일 넘게 열린 cartservice 중단 사건의 발생·복구 근거

**합성 시계 검증 통과.** 수정 전 `5fd2e4b`로 같은 입력을 실행하면 주기적 정리 직후 cartservice의 발생 표본 3개가 전부 삭제됐다. 수정본에서는 정리와 Collector 재시작을 거쳐도 발생 표본 3개가 유지됐다. 성공 표본 두 개로 **같은 사건** `738c3cb4-27ff-4f33-909b-8a2d1a497faa`이 복구됐으며, 종료 후 정확히 7일까지 원표본 5개를 조회할 수 있었다. [수정 전 실패](before-fix.txt) · [입력·사건·표본별 HTTP 응답과 SQLite 조회](http-sqlite.json)

시간은 주입한 Collector 시계의 UTC다. 실제 7일간 서비스를 중단하거나 클러스터를 조작하지 않았다. FastAPI TestClient를 통해 공개 HTTP 경로로 요청했고, 저장에는 실제 임시 SQLite 파일을 사용했다. 같은 파일을 다시 열 때마다 새 앱 인스턴스를 만들고 startup 정리까지 수행했다. 열린 사건의 첫 정리는 앱을 계속 실행해 실제 주기 작업으로 확인했다. 같은 시각 기준으로 HTTP 상세 응답과 별도 읽기 전용 SQL 조회를 대조했다.

| 관측 시각 | 사건과 원표본 |
|---|---|
| 11월 30일 00:00:15 | Ready 0에서 error, timeout, error가 5초 간격으로 관측돼 CRITICAL 1건 개방. cartservice 표본 ID는 **2·3·5**였다. |
| 12월 7일 00:00:20 | 개방 7일 5초 후 주기적 정리가 끝나자 일반 cart 성공 표본 **1**, 중간 투표와 같은 슬롯의 shipping Timeout **4**는 404. 발생 근거 2·3·5는 모두 200이고, 전체 응답이 최초 원표본과 같았다. 재시작 후에도 결과가 같았다. |
| 12월 7일 00:00:20~25 | Ready 1·TCP 성공 표본 **6**만 들어왔을 때는 열린 상태였다. 재시작 뒤 5초 후 **7**을 수신하면서 동일 ID 복구. 현재 0건·최근 복구 1건. |
| 12월 14일 00:00:25.000000 | 종료 후 정확히 7일. 재시작 후 최근 복구와 표본 **2·3·5·6·7** 모두 조회됨. |
| 12월 14일 00:00:25.000001 | 경계를 1µs 지나 다시 시작하자 사건 행과 5개 표본 행이 전부 정리됐다. 최근 복구 0건, 5개 상세 경로 모두 404. |

각 단계에서 `GET /api/v1/incidents?kind=availability`의 발생·복구 시각, ID 배열, Ready·probe 근거 문구를 확인했다. `GET /api/v1/services/{service_id}/samples/{sample_id}`의 전체 본문에는 서비스, Agent·기동 ID·seq, 출발지, 관측·수신 시각, Ready 수, 결과, 지연, 투표 여부가 있다. 보존 기간 중 이 본문을 최초 응답과 필드별로 대조했다. 이 실행은 cartservice 한 건을 집중 검증하며, 별도 회귀 테스트는 결제 외 9개 서비스와 기존 결제 규칙도 확인한다.

## 재현

저장소 루트에서 Collector 테스트 의존성이 있는 Python으로 실행한다. 출력 파일에는 새 경로를 지정한다. UUID는 실행마다 달라지며 한 실행 안에서의 동일성이 검산 대상이다.

```sh
python -B -m experiments.verify_service_retention --out /tmp/service-retention-new.json
python -B -m unittest -v src.collector.test_service_retention src.collector.test_payment_retention
```

검증 시점의 `src/collector/services.py` SHA-256은 `4f6af293021f97183d53c8bcdca6e0179a5a1ca8b2042fb4376e425766839278`였다. [독립 검산기](../../../experiments/verify_service_retention.py) · [별도 회귀 테스트 결과](regression.txt)


## 이전 버전 DB에서 9개 서비스 업그레이드

커밋 `5fd2e4b`의 쓰기 API와 8일 전 합성 시계로 결제 외 9개 서비스의 사건을 동시에 열었다. 이전 Collector로 DB 사본을 다시 열면 발생 표본 27건 전부가 404였다. 수정본의 일반 Uvicorn 실행 경로로 원래 DB를 열어 루프백 HTTP로 조회하니 27건 모두 최초 응답과 필드별로 일치했다. 서비스마다 연속된 두 슬롯에 성공 표본을 전송하고 프로세스를 다시 시작한 뒤에도 같은 9개 사건 ID에 발생 27건과 복구 18건이 남았다. 원자료에는 서비스별 사건 ID, 표본 ID, 측정·수신 시각과 응답 값이 들어 있다. [업그레이드 전후 검산 결과](upgrade-http.json)

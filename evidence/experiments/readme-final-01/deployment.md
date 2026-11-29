# 776b447의 신규 kind 배포 실측

2026-11-30 KST, 빈 임시 디렉터리에 `git archive 776b447`을 풀고 전용 kubeconfig로 단일 노드 kind 클러스터를 생성했다. 문서에 지정된 kind v0.30.0의 기존 로컬 실행 파일을 임시 PATH에 연결했고 Docker Desktop 빌드 캐시를 사용했다. 새 노드는 공식 쇼핑몰 이미지를 pull했다. 기동 초기에 readiness/liveness 경고가 있었으나 문서의 대기 시간 내에 모두 Ready가 됐다. 이미지 수동 반입, 매니페스트 수정, 장애 주입은 없었다. [환경](environment.txt) · [생성 로그](create.log) · [초기 이벤트](startup-events.txt) · [설치 명령과 결과](install.log)

| 확인 | 관측 |
|---|---|
| 앱·스토리지 | 앱 10개와 Redis Ready, 수동 주문을 위한 loadgenerator 0/0, Collector PVC 256 MiB Bound. [앱](deployments.txt) · [모니터링](monitoring.txt) |
| 수집 | Agent 테스트 35개 통과. 노드 Agent 1/1과 HEALTHY Heartbeat. 서비스 10개 UP, 상품 페이지 HTTP 200 및 본문 검증 성공. [노드](node-state.json) · [자원](latest.json) · [서비스](summary.json) · [상품](product-state.json) |
| 정상 주문 | 03:00:55 KST 주문 확인번호 `d284bf7b-ec1e-11f1-b383-76b8e8f5205e` 수신. 홈·상품·장바구니·결제가 모두 HTTP 200. [주문](order-1.json) |
| 방향·품질 | topology --all 적용 후 03:00:58 KST 기준 14개 방향선, 원시 소켓 관측 44개. 같은 300초 창의 체크아웃→결제·배송 TCP는 각각 26/26 성공, timeout 0건, NORMAL. p95는 결제 8.458 ms, 배송 87.799 ms. 표본은 기동 후 수집된 구간에 해당한다. [그래프](topology.json) · [같은 end의 원자료](observations.json) · [경로 상태](path-state.json) |

화면 검증까지 같은 클러스터를 사용한 뒤 전용 클러스터와 두 포워드를 정리했다. [실험 당시 접속 정보](endpoint-info.json) · [정리 기록](cleanup.json)

# 새 kind에서 확인한 주문과 모니터링

**2026년 11월 30일 20:55 KST**, 커밋 `17dcc8c`를 새 단일 노드 kind에 설치했다. 쇼핑몰 서비스 10개가 모두 UP이었고 주문 확인번호를 받았다. 같은 클러스터에서 리소스 화면과 통신 지도를 열어 아래 값을 확인했다.

| 확인한 것 | 실제 결과 | 증빙 |
|---|---|---|
| 서비스 10개 | 기본 화면과 요약 API 모두 UP 10, WARN·DOWN·UNKNOWN 각 0 | [기본 화면](ui/overview.png) |
| 상품 조회부터 주문 완료까지 | 홈 → 상품 → 장바구니 → 주문이 모두 HTTP 200이었다. 완료 페이지의 확인번호는 `ed78b109-ecb4-11f1-b038-9684f042e272`였다. | [주문 영수증](order.json) |
| frontend의 네트워크 속도 | 20:55:12~20:55:23 KST에 초당 수신 1,262 B, 송신 2,543.82 B. 화면에 구간과 단위가 함께 보였다. | [리소스 화면](resources.png) · [화면과 API 대조](resources-ui.json) |
| 체크아웃에서 결제·배송으로 가는 연결 | 주문 직전에는 두 방향선이 모두 없었다. 주문 후 두 선이 한 화면에 나타났다. 결제와 배송 모두 정상이고, TCP 연결 점검은 각각 25회 성공·시간 초과 0회였다. | [주문 전 지도 데이터](topology-before-order.json) · [주문 후 화면](ui/topology.png) |

**표시한 속도는 어디서 나왔나?** 같은 frontend Pod에서 11초 동안 누적 수신량은 13,882 B, 송신량은 27,982 B 늘었다. 각각 11초로 나누면 화면의 값이 나온다. 앞선 13초 구간도 확인했다. 새로 계산한 행과 5초 뒤 다시 표시한 행에서 시작·끝 시각과 속도가 같았고, 화면은 두 행을 ‘신규 측정 구간’과 ‘최근 측정 구간 재표시’로 구별했다. 화면의 시계는 UTC다. [frontend 저장 이력](frontend-history.json)

**어느 경로가 보였나?** 주문 전후 전체 방향선은 6개에서 14개로 늘었다. 체크아웃에서 결제·배송으로 향하는 두 선은 앱에서 실제 데이터를 주고받은 소켓으로 확인했다. 선에 붙은 수치는 별도 점검기가 TCP 연결을 여는 데 걸린 시간이다. 화면의 p95는 결제 2.27 ms, 배송 2.15 ms였고, 같은 시각의 각 25개 점검 표본으로 다시 계산한 값과 일치했다. [관측 원자료와 연결 점검](observations.json) · [브라우저가 받은 API와 화면 값](ui/capture.json)

## 설치와 정리

1. GitHub main과 로컬 HEAD가 `17dcc8c29b9b85697c6315b808fe61ba0f96730c`로 일치하는지 확인했다. 빈 디렉터리에 `git archive`로 해당 소스만 풀었다. 기존 Docker Desktop 엔진과 빌드 캐시를 사용했고, 새 클러스터에는 전용 kubeconfig와 새 저장 볼륨을 만들었다. 사용한 버전은 Docker 29.2.1(ARM64), kind 0.30.0, kubectl 1.34.1이다. [클러스터 생성 기록](create.log)
2. README가 연결하는 [기본 설치](../../../deploy/README.md), [경로 점검기](../../../deploy/paths/README.md), [통신 관측기](../../../deploy/topology/README.md)의 절차를 따랐다. 기동 중 일부 앱의 상태 점검이 시간 초과됐고, 설치 완료 뒤 쇼핑몰과 Redis, 모니터링을 포함한 Pod 15개가 모두 준비됐다. 실행 중인 핵심 소스 7개의 SHA-256이 배포 커밋과 일치했다. [설치 명령과 로그](install.log) · [기동 경고](startup-warnings.txt) · [Pod·이미지·저장 볼륨](deployment.json)
3. frontend와 Collector를 로컬 18091·18092번 포트로 연결했다. `python3 -B deploy/normal_order.py --port 18091`로 주문하고 Chrome에서 기본 화면, `/resources?service=frontend`, `/topology`를 확인했다. 실험 후 두 포트포워드와 이번 클러스터 `boutique-e2-5aysc4`를 정리했다. 설치 전후 기존 kind 목록은 동일했다. [실행 환경](endpoint-info.json) · [정리 결과](cleanup.json)

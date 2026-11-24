# Online Boutique 분산 모니터링

기존 쇼핑몰의 결제 서비스를 외부에서 점검하고, 중단과 복구를 한 화면에서 확인하는 분산처리 과제다. Kubernetes에 Online Boutique의 앱 서비스 10개를 배포한다. 현재 모니터링 구현 범위는 결제 서비스 한 개와 E2 서비스 중단 실험이다. 전체 과제의 범위와 배점은 [제품 요구사항](PRD.md)에 있다.

## 실행과 확인

1. [로컬 배포 가이드](deploy/README.md)를 따라 전용 kind 클러스터에 쇼핑몰, 결제 점검 Agent, Collector를 배포한다.
2. 가이드의 포트 포워딩을 실행한 뒤 `http://127.0.0.1:18092/`에서 결제 상태와 사건 이력을 확인한다. `python3 deploy/normal_order.py --port 18091`로 테스트 주문 한 건을 생성하고 확인번호를 받는다.
3. [E2 기록지](experiments/e2-record.md)의 사전 조건과 원복 절차에 따라 실험한다. 결제 복제 수, 사용자 주문 결과, 표본의 관측 시각과 사건 판정 시각을 함께 기록한다.

## 구현과 검증 자료

| 자료 | 내용 |
|---|---|
| [Agent](src/agent/payment_agent.py) · [Collector](src/collector/main.py) | Ready 엔드포인트 수와 TCP 점검 결과를 5초마다 수집·저장한다. |
| [탐지 규칙](src/detection/payment.py) · [화면](src/dashboard/index.html) | 지정 출발지의 3개 연속 실패 주기로 장애를 열고, 2개 연속 정상 주기로 같은 사건을 닫는다. |
| [API 계약](docs/payment-api.md) · [정상 기준 자료](deploy/baseline/) | 전송 단위, 결측 처리, 실제 정상 주문과 상태 표본을 확인한다. |
| [합성 검증](experiments/e2-review.md) · [실제 장애 실험 보고서](reports/experiments.md) | 재전송·결측 등 규칙의 경계 조건과 실제 클러스터에서 관측한 주문·사건을 각각 검증한다. |

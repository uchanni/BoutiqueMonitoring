# 두 목적지 경로 품질 수용 기준

E5 클러스터의 checkoutservice Pod에서 shippingservice Service의 TCP 50051에만 350 ms 지연과 100% 손실을 각각 한 번 적용한다. 지연 원복 및 같은 사건 복구 후 차단을 시작한다. 각 주입에는 원래 noqueue, Pod UID·네트워크 네임스페이스 inode 확인과 노드 측 110초 종료 타이머가 필요하다.

실제 주문 영수증과 양쪽 경로의 송수신 데이터가 있는 앱 소켓을 확인한다. 한 Chrome 탭의 1440×900 화면에서 결제 경로는 계속 NORMAL이고 배송은 NORMAL → WARN → NORMAL → FAILED → NORMAL이어야 한다. 두 사건은 각기 연속 세 번의 지연 또는 실패로 열리고, 250 ms 이하 두 번 연속 성공하면 각각 같은 ID로 닫힌다. 결제 경로의 같은 기간 오탐과 기대한 배송 사건의 미탐을 센다.

매 장면마다 동일 조회 시각 직전 300초의 목적지별 원표본으로 성공 지연 nearest-rank p95, Timeout 및 실제 시도 수를 검산한다. 독립 가용성은 지정 관측원 payment-probe의 Ready 수·TCP 성공·열린 가용성 사건 부재로 확인하며, 서비스 요약의 경로 경고 합성 여부도 기록한다. 각 캡처의 PNG 해시와 viewport를 대조한다.

# e1-live-01 · 주입 전 기준

대상은 전용 kind-boutique-e2-rdvsny의 boutique/frontend, 컨테이너 server(기존 CPU limit 0.200 core)다. 대조군은 같은 네임스페이스의 paymentservice/server다. UID, startTime, 실제 limit, 클러스터·배포 상태를 시작 전 기록한다. 두 대상 모두에서 신선한 CPU 관측을 확인하고, 정상 주문을 1건 완료하며, 대상에 열려 있는 CPU 사건이 없을 때 시작한다. 실행 신호는 /private/tmp/boutique-e1-ready 내용 e1-frontend-20261125-ready다.

| 구간 | 관측·판정 |
|---|---|
| 정상 대조 | 정상 주문 완료 뒤 30초 이상 CPU·사건을 관측한다. baseline 시작부터 T1까지의 정상 관측 시간과 대상·대조의 서로 다른 원시 시각 수를 남긴다. 대상과 대조군의 CPU 시계열을 둘 다 저장한다. |
| 제한된 요청 | loopback으로 포워딩한 기존 frontend의 한 정적 파일을 읽는다. 실험 대상·경로 고정, 정상 HTTP GET, 동시 요청 8개 이하, 120초 이내 종료. 별도 앱·리소스 제한 변경은 없다. T1은 요청 시작 UTC, T3는 마지막 요청이 끝난 뒤 트래픽을 해제한 UTC다. 연속 HTTP 오류가 발생하면 조기에 종료한다. |
| 기대 사건 | frontend/server의 동일 Pod UID·컨테이너 기동에서 CPU cores / CPU limit cores × 100 ≥ 80인 서로 다른 연속 CPU 관측 3회로 WARN(심각도 WARNING) 사건 1건. 대상에 limit 0.200이면 경계는 0.160 core다. 중복 원시 시각은 한 번만 센다. T2는 해당 사건의 opened_at이다. 탐지 관측 종료는 T3이다. |
| 복구 | 부하 해제 후 180초 안에 동일 컨테이너에서 70% 미만(0.140 core 미만) 2회 연속으로 같은 사건 ID의 recovered_at(T4)이 채워져야 한다. T2−T1, T4−T3은 초로 계산한다. 정상·WARN·복구 화면의 대상·시각·ID를 같은 실행에 연결한다. |
| 오탐·미탐 | 정상 구간 신규 오탐 / 실제 관측 시간(시간), 유효 주입 중 미탐 / 유효 주입 수, 예상 밖 사건과 원시값을 보고한다. frontend 원시값 자체가 개방 조건에 도달하지 못하면 임계 부하 미달로 기록한다. 충분한 근거 관측이 있는데 사건이 없으면 미탐이다. 다른 서비스에서 실제 임계 초과가 확인되면 별도 실제 사건으로 기록하고, 확인할 수 없으면 미판정이다. |
| 증거 | 타임라인, 정상 주문, 요청 수·HTTP 결과·기간, CPU 최신 API·대상/대조 이력, kubelet 원시 nanocores·시각과 Pod limit, 모든 CPU 사건, Heartbeat 및 기존 결제 상태, 대시보드의 정상·WARN·복구 화면. |

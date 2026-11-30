# Online Boutique 분산 모니터링

Online Boutique의 앱 서비스 10개를 Kubernetes에 배포하고, 노드와 각 서비스 Pod의 CPU·메모리·네트워크 사용량을 수집한다. 노드별 Heartbeat로 관측 단절을 감시하고, 앱 컨테이너의 CPU가 설정된 한도를 얼마나 사용하는지 추적한다. frontend에 일반 HTTP 요청을 집중한 E1 실험에서 CPU 과부하 경고와 복구를 검증했다. 서비스 가용성은 10개 앱의 Ready 엔드포인트 수와 독립 probe 결과로 판정한다. 결제 서비스의 실제 중단과 복구는 E2에서 검증했다. 체크아웃→결제 경로의 지연(E3)과 연결 실패(E4)는 같은 결제 포트로 가는 독립 경로와 비교해 판정한다. 전체 과제의 범위와 배점은 [제품 요구사항](PRD.md)에 있다.

제출 전 검토 자료에서 기본 125점의 항목별 근거와 E1–E5·보너스 L1–L3의 실측 자료를 확인할 수 있다. [채점 기준별 점검표](reports/final-rubric.md) · [커밋 776b447의 새 환경 배포 결과](evidence/experiments/readme-final-01/README.md)

## 실행과 확인

1. [로컬 배포 가이드](deploy/README.md)를 따라 새 kind 클러스터에 쇼핑몰, Collector, 서비스 점검 Agent, 경로 probe와 노드별 Agent를 배포한다. 가이드의 종료 명령은 시연을 마친 뒤 실행한다.
2. 가이드의 포트 포워딩을 실행한 뒤 `http://127.0.0.1:18092/`에서 앱 서비스 10개의 상태와 UP·WARN·DOWN·UNKNOWN 개수를 확인한다. 결제 사건 이력과 체크아웃·대조 경로의 연결 시간 및 15분 p95는 `/payment`에서 확인한다. 같은 주소의 `/resources`에서는 노드의 마지막 Heartbeat와 서비스별 Pod 사용량·추이를 확인한다. `python3 deploy/normal_order.py --port 18091`로 테스트 주문 한 건을 생성하고 확인번호를 받는다.
3. `/resources?service=frontend`에서 frontend의 컨테이너 CPU, 한도 대비 사용률, 결제 대조값과 CPU 사건을 확인한다. E1 판정은 서로 다른 원시 CPU 관측을 기준으로 한다. 80% 이상이 3회 연속이면 경고를 열고 70% 미만이 2회 연속이면 같은 사건을 닫는다.
4. [E2 기록지](experiments/e2-record.md)의 사전 조건과 원복 절차에 따라 실험한다. 결제 복제 수, 사용자 주문 결과, 표본의 관측 시각과 사건 판정 시각을 함께 기록한다.
5. 노드 장애 실험에는 [E5 전용 VM 세 대](deploy/e5/README.md)를 사용한다. `/resources?node=e5-worker-b`에서 결제 워커를 선택하면 마지막 Heartbeat, 장애 직전의 Pod 배치, 같은 사건의 개방·복구 시각을 확인할 수 있다.

브라우저 시연은 Node.js 20 이상에서 저장소 루트의 `npm ci`로 준비한다. 저장된 화면과 사건은 Python 3.11 이상으로 검산할 수 있다. [E1–E5 검산 명령](experiments/README.md) · [새 kind 설치 실측](evidence/experiments/readme-clean-01/README.md)

## 10개 서비스 전체 현황

기본 화면 상단의 **상품 조회**에서 대표 상품 페이지가 열렸는지 확인할 수 있다. HTTP 코드, 상품 ID 확인 여부, 완료 시각과 최근 5분의 실패/시도 건수를 표시한다. 10개 서비스가 모두 UP이어도 상품 요청이 실패하면 두 결과를 같은 화면에서 볼 수 있다. [상품 조회 판정과 결측 기준](docs/service-summary-api.md#상품-상세-페이지-관측)

기본 화면은 5초마다 갱신된다. 처음에는 결제 서비스의 추이를 보여준다. 다른 서비스를 선택하면 10개 서비스의 상태와 개수를 계속 보면서 해당 서비스의 CPU 사용량(코어), 메모리 작업 집합(MiB), 점검 지연 p95(ms), Timeout 건수를 최근 15분 동안 1분 단위로 확인할 수 있다. 점검을 시도했지만 시간 초과가 없으면 0건, 점검 시도 자체가 없으면 빈 구간으로 표시한다. 각 서비스의 판정 근거에서 관측 시각과 원시 표본을 확인할 수 있다. [서비스 추이 시연 화면](evidence/dashboard/service-trends-live-01/trends.png) · [서비스 추이 API](docs/service-trends-api.md)

**현재 장애**에서는 어떤 대상에서 언제부터 문제가 관측됐는지 본다. **최근 7일 복구·종료**에서는 같은 사건 ID의 발생 시각과 종료 시각을 확인한다. CPU 과부하의 경우 사용률이 낮아졌다면 복구 표본을, Pod가 교체됐다면 이전·새 UID를 표시한다. 서비스 중단만 보면 Ready 엔드포인트와 HTTP 또는 TCP 점검으로 가용성을 판정한 사건을 찾을 수 있다. 각 패널의 상세 보기에는 사건 ID, 판정 규칙과 발생·복구 표본 ID가 함께 표시된다. 복구 목록은 최근 7일 중 최신 10건을 제공한다. [실제 서비스 복구 화면](evidence/dashboard/incidents-live-01/availability.png) · [사건 조회 계약](docs/incidents-api.md)

가용성 장애가 7일 넘게 열려 있어도 발생 근거 3건을 조회할 수 있다. 복구 후에는 같은 사건에서 발생 3건과 복구 2건의 Ready 수와 HTTP/TCP 점검 결과를 확인한다. 근거는 복구 시각부터 정확히 7일까지 보존한다. [장기 장애 보존 검증](evidence/experiments/service-retention-synthetic-01/README.md) · [기존 E5 배포 전후 사건·화면 대조](evidence/experiments/collector-retention-upgrade-live-01/README.md)

E1에서는 frontend에 실제 CPU 부하를 주자 기본 화면의 서비스 10개 중 frontend만 WARN으로 바뀌었다. 현재 장애 카드에는 CPU 한도 대비 사용률 80% 이상인 세 표본이, 부하 종료 후 최근 복구 카드에는 70% 미만인 두 표본이 같은 사건 ID로 표시됐다. [정상](evidence/dashboard/cpu-overview-live-02/normal.png) · [과부하](evidence/dashboard/cpu-overview-live-02/warn.png) · [복구](evidence/dashboard/cpu-overview-live-02/recovered.png) · [검산 결과](reports/experiments.md#기본-대시보드에서-frontend-cpu-과부하와-복구-확인)

frontend CPU 경고가 열린 채로 Pod를 교체한 후속 실험에서는 이전 사건이 현재 장애에서 사라지고 같은 ID가 이력에 한 번 남았다. 이력의 ‘Pod 교체로 종료’에서 종료 시각과 두 Pod UID를 확인할 수 있다. [정상](evidence/experiments/cpu-pod-replacement-live-01/screen/normal.png) · [과부하](evidence/experiments/cpu-pod-replacement-live-01/screen/warn.png) · [교체 종료](evidence/experiments/cpu-pod-replacement-live-01/screen/recovered.png) · [실험 보고서](evidence/experiments/cpu-pod-replacement-live-01/README.md)

결제 서비스를 실제로 중단·복구한 시연에서는 같은 탭에서 결제가 DOWN으로 바뀌고, 같은 사건 ID가 현재 장애에서 최근 복구로 이동했다. [정상 화면](evidence/dashboard/payment-incident-live-01/normal.png) · [중단 화면](evidence/dashboard/payment-incident-live-01/down.png) · [복구 화면](evidence/dashboard/payment-incident-live-01/recovered.png) · [실험 결과](reports/experiments.md#기본-대시보드에서-결제-사건의-발생과-복구-확인)

체크아웃에서 결제로 연결하는 경로에 350ms 지연을 적용한 E3 시연에서는 현재 장애 패널에 출발지·목적지, 임계값, 연속 세 번의 연결 시간이 표시됐다. 지연을 제거하자 같은 사건이 최근 복구로 이동했다. [정상 화면](evidence/dashboard/path-delay-overview-live-01/normal.png) · [지연 화면](evidence/dashboard/path-delay-overview-live-01/delay.png) · [복구 화면](evidence/dashboard/path-delay-overview-live-01/recovered.png) · [실험 결과](reports/experiments.md#기본-대시보드에서-경로-지연-식별)

E4에서는 체크아웃→결제 연결만 차단했다. 두 서비스 행에 같은 경로로 인한 WARN이 표시되고, 현재 장애에는 연속 Timeout 3회의 CRITICAL 경로 사건이 열렸다. 같은 주기에 독립 결제 가용성 점검은 성공했다. [정상 화면](evidence/dashboard/path-failure-overview-live-01/normal.png) · [차단 화면](evidence/dashboard/path-failure-overview-live-01/blocked.png) · [복구 화면](evidence/dashboard/path-failure-overview-live-01/recovered.png) · [실험 결과](reports/experiments.md#기본-대시보드에서-경로-차단과-서비스-중단-구분)

결제 워커를 중지한 E5에서는 노드가 먼저 Heartbeat 단절로 SUSPECTED가 됐고 결제는 UNKNOWN으로 표시됐다. 기본 화면에서 열린 노드 단절의 근거와 결제 행의 가용성 판정을 함께 볼 수 있다. 이후 Ready와 TCP 표본이 중단 조건을 충족하자 결제에 별도 사건이 열렸다. [정상](evidence/dashboard/node-stop-overview-live-01/normal.png) · [노드 중지 상세](evidence/dashboard/node-stop-overview-live-01/stopped-detail.png) · [결제 중단](evidence/dashboard/node-stop-overview-live-01/payment-impact.png) · [복구](evidence/dashboard/node-stop-overview-live-01/recovered.png) · [검증 결과](reports/experiments.md#기본-대시보드에서-워커와-결제의-상태-구분) · [수정된 기본 화면에서 같은 중지 장면 보기](evidence/dashboard/e5-overview-layout-replay-01/stopped.png)

Collector에 포트 포워딩한 뒤 아래 요청을 실행하면 10개 서비스의 상태별 개수와 서비스별 판정 근거를 받는다. `UNKNOWN`은 관측이 없거나 오래됐거나 Ready 수와 점검 결과가 정상·중단을 뒷받침하지 못할 때 표시한다. frontend는 HTTP 상태를, 나머지 서비스는 TCP 포트에 새 연결을 열 수 있는지를 점검한다. 주문 완료 여부는 별도 주문으로 확인한다. [응답 필드와 원시 표본 조회](docs/service-summary-api.md)

```sh
curl -fsS http://127.0.0.1:18092/api/v1/services/summary | python3 -m json.tool
```

전용 VM 세 대에서 10개 서비스의 표본 20건을 Agent 전송 로그·상세 API와 대조하고, 같은 시점의 15분 집계를 원자료로 재계산했다. [실측 결과와 검산 방법](evidence/experiments/service-summary-live-01/README.md)

상품 조회 카드를 추가하기 전 배포본에서 장애를 주입하지 않고 30분간 상품을 조회했다. 서비스 10개의 표본 3,600건과 노드 Heartbeat 1,080건을 수신했고, 실제 상품 요청 180건 중 HTTP 500은 54건이었다. 이 중 11건에서 기본 화면은 서비스 10개를 모두 UP으로 표시했다. [30분 실측·화면·원자료](evidence/experiments/normal-30m-live-01/README.md)

상품 조회 카드를 추가한 뒤 같은 30분 검증을 반복했다. 실제 브라우저에서 외부 HTTP 500과 서비스 10 UP이 겹친 22건 중 19건은 카드에도 최신 실패가 보였다. 3건은 최신 성공과 최근 5분 실패 이력이 함께 보였다. 포트포워딩 단절로 대조할 화면이 없던 외부 요청 16건을 제외한 결과다. [재검증 결과·화면·원자료](evidence/experiments/product-30m-live-01/README.md)

E5에서 반복된 장바구니 HTTP 500은 cartservice가 기존 128Mi 한도에 도달해 OOM으로 종료된 시각과 일치했다. E5 전용 배포 설정에서 메모리 한도를 256Mi로 높이고, 같은 세션의 상품 조회·장바구니·주문 확인번호와 컨테이너 메모리를 함께 검증했다. [장바구니 복구 실측](evidence/experiments/cart-recovery-live-01/README.md) · [배포 설정](deploy/e5/workloads/cartservice-memory.patch.yaml)

E5 보존 정책 배포본(Collector `service-retention-v1`, cartservice 256Mi)에서는 30분간 외부 상품 조회 180회가 모두 성공했다. 서비스 10개의 가용성 슬롯과 세 노드 Heartbeat는 모두 수신됐고, 완료 시점의 화면으로 대조한 179회가 전부 일치했다. 서비스별 Pod 네트워크 속도 결측도 기록했다. [보존 정책 배포본 30분 검증](evidence/experiments/retention-product-30m-live-02/README.md)

후속 E5 배포에서 Pod 네트워크 속도의 원래 측정 구간을 보존했다. 서비스 10개의 5분 실측에서 RX·TX 결측이 각각 398/600행에서 4/600행으로 줄었다. 리소스 화면에서 새로 계산한 속도와 직전 구간을 다시 표시한 값을 구별할 수 있다. [kubelet 원표본 대조와 전후 실측](evidence/experiments/network-interval-e5-01/README.md)

## 구현과 검증 자료

### 보너스 L1 · 서비스 통신 토폴로지

기본 화면 상단의 **통신 토폴로지**(`/topology`)를 열면 최근 5분에 통신한 앱을 출발지 → 목적지로 볼 수 있다. E5 클러스터에서 주문 전에는 서비스 10개와 경로 0개가 보였고, 정상 주문 직후에는 TCP 표본 26건이 14개 방향 경로로 표시됐다. 그중 `frontend → checkoutservice → paymentservice` 두 구간의 Pod UID와 주소를 클러스터에서 확인했다. [관측기 설치](deploy/topology/README.md) · [주문 전 화면](evidence/bonus/l1-live-01/before.png) · [주문 후 화면](evidence/bonus/l1-live-01/after.png) · [연결 원자료](evidence/bonus/l1-live-01/README.md)

### 보너스 L2 · 체크아웃의 결제·배송 경로 품질 비교

체크아웃 → 결제와 체크아웃 → 배송의 현재 상태, 최근 5분간 새 TCP 연결의 성공 지연 p95, Timeout/전체 시도를 같은 화면에서 확인한다. 각 방향선은 정상·지연·실패를 색·선 모양·라벨로 표시한다. 결제 서비스 자체의 가용성은 상단에 따로 표시한다. [배송 지연·차단 및 정상 결제 경로 동시 비교](evidence/bonus/l2-multiroute-live-01/README.md) · [기존 결제 지연·차단 증빙](evidence/bonus/l2-live-01/README.md) · [수집·판정 원리](docs/architecture.md#서비스-통신-그래프)

### 보너스 L3 · 실제 호출자의 자동 발견과 5분 만료

`/topology`는 frontend를 호출한 Pod의 실제 통신 표본에서 새 서비스 이름을 읽어 방향선을 그린다. 실행 때마다 이름이 바뀌는 호출자를 사전 등록할 필요가 없다. 출발 서비스와 방향선의 마지막 표본이 5분 창에서 빠지면 다음 갱신에 반영된다. 기본 대시보드의 가용성 집계 대상은 기존 10개다. [라이브 실험과 3개 화면](evidence/bonus/l3-live-01/README.md) · [서비스 식별과 만료 경계](docs/architecture.md#l3-서비스-식별과-방향선-만료)

### 기본 과제

| 자료 | 내용 |
|---|---|
| [Agent](src/agent/payment_agent.py) · [Collector](src/collector/main.py) | Ready 엔드포인트 수와 TCP 점검 결과를 5초마다 수집·저장한다. |
| [탐지 규칙](src/detection/payment.py) · [화면](src/dashboard/index.html) | 지정 출발지의 3개 연속 실패 주기로 장애를 열고, 2개 연속 정상 주기로 같은 사건을 닫는다. |
| [API 계약](docs/payment-api.md) · [정상 기준 자료](deploy/baseline/) | 전송 단위, 결측 처리, 실제 정상 주문과 상태 표본을 확인한다. |
| [합성 검증](experiments/e2-review.md) · [실제 장애 실험 보고서](reports/experiments.md) | 재전송·결측 등 규칙의 경계 조건과 실제 클러스터에서 관측한 주문·사건을 각각 검증한다. |
| [노드 Agent](src/agent/node_agent.py) · [리소스 API](docs/resource-api.md) · [시스템 구성](docs/architecture.md) | 노드와 Pod를 식별하고 kubelet 카운터로부터 CPU 코어, 메모리 바이트, 초당 수신·송신 바이트를 구한다. |
| [리소스 검증 보고서](reports/resources.md) · [실제 화면](evidence/dashboard/resources-live-01/pod.png) | 단일 노드 쇼핑몰에서 앱 10개의 표본과 조회 결과를 대조했다. |
| [두 노드의 관측 기록](evidence/experiments/resources-multinode-01/observations.json) | 별도 kind 클러스터의 컨트롤 플레인과 워커에서 각 Agent의 Heartbeat와 노드 통계가 한 Collector에 갱신됐다. |
| [E1 실험 보고서](reports/experiments.md) · [경고 화면](evidence/dashboard/e1-live-01/warn.png) · [복구 화면](evidence/dashboard/e1-live-01/recovered.png) | frontend의 0.2코어 한도 대비 사용률, 결제 대조군, 사건의 개방·복구 근거를 한 실행에서 확인했다. |
| [E3 경로 API](docs/path-api.md) · [경고 화면](evidence/dashboard/e3-live-01/warn.png) · [복구 화면](evidence/dashboard/e3-live-01/recovered.png) | 체크아웃 경로에 350ms 지연을 적용했을 때 해당 경로에 경고가 열렸다. 대조 경로와 실제 주문 결과, 원복 후 같은 사건 ID를 확인했다. |
| [E4 실험 보고서](reports/experiments.md) · [실패 화면](evidence/dashboard/e4-live-01/failed.png) · [복구 화면](evidence/dashboard/e4-live-01/recovered.png) | 체크아웃 경로의 연결 5회가 모두 시간 초과되는 동안 독립 경로는 5회 모두 성공했다. 차단 해제 후 같은 CRITICAL 사건이 닫히고 새 주문이 완료됐다. |
| [E5 실험 보고서](reports/experiments.md) · [단절 의심 화면](evidence/dashboard/e5-live-01/suspected.png) · [복구 화면](evidence/dashboard/e5-live-01/recovered.png) | 결제 워커 VM을 중지하자 마지막 유효 Heartbeat로부터 약 21초 뒤에 해당 노드의 경고가 열렸다. 다른 두 VM은 계속 표본을 보냈고, 워커 복귀 후 두 유효 표본이 같은 경고를 닫았다. |

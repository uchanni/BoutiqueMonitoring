# 단일 노드 정상 주문 재현

프로젝트 루트에서 Docker 엔진, kind v0.30.0과 kubectl v1.34.x를 사용한다. 이번 실측은 Docker Desktop의 Linux/ARM64 노드 한 대에서 수행했다. kind가 없는 환경에서는 [공식 설치 안내](https://kind.sigs.k8s.io/docs/user/quick-start/#installation)의 OS·아키텍처별 바이너리와 릴리스 체크섬을 확인한다.

노드 중지 실험은 [E5 전용 VM 배포](e5/README.md)를 사용한다. 아래 단일 노드 배포는 정상 주문과 서비스·통신 장애 실험용이다.

## 전용 클러스터

같은 셸에서 실행한다. 새 임시 디렉터리로 실행마다 고유한 클러스터 이름과 kubeconfig를 만든다. macOS Docker Desktop에서는 먼저 `docker desktop start` 후 `docker --context desktop-linux info`로 응답을 확인한다.

```sh
export DOCKER_CONTEXT=desktop-linux
export KIND_EXPERIMENTAL_PROVIDER=docker
run_dir=$(mktemp -d "${TMPDIR:-/tmp}/boutique-e2.XXXXXX")
export KUBECONFIG="$run_dir/kubeconfig"
cluster="boutique-e2-$(basename "$run_dir" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')"
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
ctx="kind-$cluster"
kubectl --context "$ctx" get nodes -o wide
kubectl --context "$ctx" apply -k deploy/boutique
kubectl --context "$ctx" -n boutique wait --for=condition=Available deploy -l 'app!=loadgenerator' --timeout=10m
kubectl --context "$ctx" -n boutique get deploy -o wide
```

앱 원본은 [Online Boutique v0.10.7](https://github.com/GoogleCloudPlatform/microservices-demo/blob/v0.10.7/release/kubernetes-manifests.yaml)이다. `deploy/boutique/upstream-v0.10.7.yaml`의 SHA-256은 `ae3c20181c051048e6a5cae51fa530681affa4043ba60ae95d4f39e1262f2744`다. 오버레이는 앱을 `boutique` 네임스페이스에 두고 외부 프런트엔드를 ClusterIP로 설정한다. 수동 주문을 식별하도록 loadgenerator의 복제 수는 0이다. 상품·장바구니·결제 등 대상 10개와 Redis의 Ready 수를 확인한다.

## Agent와 Collector

```sh
python3 -B -m unittest discover -s src/agent -v
docker build -t boutique-payment-agent:summary-v1 src/agent
docker build -t boutique-product-probe:product-v1 -f src/agent/Dockerfile.product src/agent
docker build -t boutique-payment-collector:network-interval-v1 -f deploy/collector/Dockerfile .
kind load docker-image boutique-payment-agent:summary-v1 boutique-product-probe:product-v1 boutique-payment-collector:network-interval-v1 --name "$cluster"
kubectl --context "$ctx" apply -f deploy/payment-agent.yaml
kubectl --context "$ctx" apply -f deploy/collector/collector.yaml
kubectl --context "$ctx" apply -f deploy/product-probe.yaml
kubectl --context "$ctx" -n monitoring rollout status deploy/collector
kubectl --context "$ctx" -n monitoring rollout status deploy/payment-probe
kubectl --context "$ctx" -n monitoring rollout status deploy/product-probe
kubectl --context "$ctx" -n monitoring get pvc
kubectl --context "$ctx" -n monitoring logs deploy/payment-probe --tail=5
```

독립 probe는 `monitoring/payment-probe`에서 동작한다. 5초마다 `boutique`의 EndpointSlice 목록을 읽어 서비스별 Ready 수를 구하고, frontend에는 Service 포트 80으로 HTTP GET `/_healthz`를, 내부 서비스 9개에는 각 Service 포트로 TCP 연결을 시도한다. 예를 들어 emailservice는 probe에서 포트 5000으로 접속하고 Kubernetes가 컨테이너 포트 8080으로 전달한다. 같은 Pod가 여러 Slice에 나타나면 한 번만 센다. 목록 조회에 실패한 경우 Ready 수는 null이다.

결제 표본은 기존 `POST /api/v1/payment-samples`에, 나머지 9개 서비스 표본은 `POST /api/v1/service-samples`에 보낸다. Collector는 PVC의 SQLite에 관측 시각·수신 시각과 표본 키를 기록한다. 노드·Pod 자원과 Heartbeat는 아래의 DaemonSet이 전송한다. [10개 서비스 요약 API](../docs/service-summary-api.md)

독립된 `monitoring/product-probe`는 5초 주기로 frontend의 상품 페이지 `GET /product/OLJCESPC7Z`를 요청한다. 같은 상품의 숨은 폼 필드와 HTTP 200 응답을 함께 확인하고 상태 코드·성공 여부·소요 시간·관측 시각을 Collector에 보낸다. 이 요청은 상품 상세 화면을 실제로 구성하므로 내부 앱 호출과 소량의 트래픽이 발생한다. 실패한 GET은 한 주기에 한 번만 실행한다.

## E3·E4 경로 측정

Collector가 준비되면 [경로 probe 배포 안내](paths/README.md)를 따라 체크아웃 Pod와 결제 대조 Pod에 측정 컨테이너를 배치한다. `GET /api/v1/path-state`에서 두 출발지가 모두 최근 성공 표본을 보내는지 확인한다.

## 노드별 DaemonSet과 kubelet 인증

위에서 준비한 kind 클러스터의 `monitoring`·`boutique` 네임스페이스와 자원 API를 제공하는 Collector를 사용한다. Agent는 독립적인 두 작업으로 5초마다 Heartbeat와 해당 노드의 자원 스냅샷을 POST한다. kubelet 조회나 스냅샷 전송이 지연돼도 Heartbeat 작업은 계속된다.

```sh
python3 -B -m unittest discover -s src/agent -v
python3 -B deploy/node-agent/kind-serving-ca.py --cluster "$cluster" --kubeconfig "$KUBECONFIG"
docker build -t boutique-node-agent:network-interval-v1 -f src/agent/Dockerfile.node src/agent
kind load docker-image boutique-node-agent:network-interval-v1 --name "$cluster"
kubectl --context "$ctx" apply -f deploy/node-agent/agent.yaml
kubectl --context "$ctx" -n monitoring rollout status ds/node-agent
kubectl --context "$ctx" -n monitoring get pods -l app=node-agent -o wide
kubectl --context "$ctx" -n monitoring logs -l app=node-agent --tail=6
```

kind에서는 노드마다 자체 kubelet serving CA가 있다. 준비 스크립트는 전용 kubeconfig의 노드 이름과 Docker의 kind 클러스터 라벨을 대조하고, 노드 컨테이너의 **공개** 인증서 묶음에서 체인과 DNS 이름을 검증해 CA 인증서만 `monitoring/node-agent-serving-ca` ConfigMap에 넣는다. 노드를 다시 만들거나 CA가 교체되면 스크립트를 다시 실행한다. 다른 Kubernetes 환경에서는 동일 ConfigMap의 `<노드이름>.crt` 키에 관리자가 확인한 serving CA를 제공한다. 인증서는 노드 이름의 DNS SAN을 포함해야 한다.

Agent는 Downward API로 받은 hostIP의 10250 포트에 연결하고 노드 DNS 이름으로 TLS 인증서를 검증한다. 매 요청에 현재 ServiceAccount 토큰을 읽는다. kubelet 권한은 `get nodes/stats`, 서비스 매핑 권한은 `boutique`의 `list pods`다. kubelet과 Pod 목록 API가 모두 응답해야 스냅샷을 만든다. [공식 kubelet 접근 제어](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-authn-authz/#kubelet-authorization) · [실환경 RBAC 조회 결과](node-agent/live/effective-rbac.json)

Pod 교체 확인에 쓰는 목록은 `boutique` 네임스페이스 전체이며, CPU·자원 행은 이 목록에서 현재 노드와 공식 앱 10개를 골라 만든다. [Pod 교체 증거 계약](../docs/cpu-inventory.md) Summary의 Pod와 API 메타데이터는 namespace·Pod UID로 연결한다. 노드 행의 Pod 식별 필드는 null이다. CPU는 `usageNanoCores / 10⁹` 코어, 메모리는 `workingSetBytes` 바이트다. 네트워크는 Summary가 보고하는 기본 인터페이스의 누적 RX/TX 바이트다. 각 방향의 초당 바이트는 같은 UID·시작 시각·인터페이스의 두 카운터 차이를 **kubelet network.time의 차이**로 나눈다. 첫 읽기, 역행, 새 UID, 감소한 방향의 카운터와 누락 필드는 해당 속도를 null로 기록한다. 같은 원시 측정 시각과 카운터를 다시 읽으면 마지막 실제 구간 평균을 종료 시각부터 최대 20초까지 표시하며 원래 구간과 재표시 상태를 함께 기록한다. [Kubernetes v1.34 통계 필드](https://github.com/kubernetes/kubelet/blob/v0.34.0/pkg/apis/stats/v1alpha1/types.go)

로그에는 요청 경로, 메시지 키, 관측 UTC 및 HTTP 상태가 남는다. 증거용으로 기동 후 처음 여섯 스냅샷에는 같은 조회에서 읽은 kubelet 필드와 실제 전송 본문도 남긴다. Collector 포트포워드가 열린 동안 `/api/v1/resources/latest`로 노드와 Pod를 확인하고, `/api/v1/resources/history?pod_uid=<UID>`로 같은 UID의 연속 표본을 조회한다. [전송·조회 계약](../docs/resource-api.md) · [실제 적용된 DaemonSet](node-agent/live/deployed-daemonset.yaml)

## 주문과 상태 확인

```sh
kubectl --context "$ctx" -n boutique port-forward --address 127.0.0.1 svc/frontend 18091:80 &
frontend_pf=$!
kubectl --context "$ctx" -n monitoring port-forward --address 127.0.0.1 svc/collector 18092:8000 &
collector_pf=$!
# 두 포트가 Forwarding 상태에 들어온 뒤 실행한다.
python3 -B deploy/normal_order.py --port 18091
curl -fsS http://127.0.0.1:18092/api/v1/services/summary
curl -fsS http://127.0.0.1:18092/api/v1/incidents
curl -fsS http://127.0.0.1:18092/api/v1/services/paymentservice/trends
curl -fsS http://127.0.0.1:18092/api/v1/payment-state
```

주문 스크립트는 상품 페이지부터 주문 확인까지 한 세션의 쿠키를 유지하고, 주문 완료 문구와 확인번호를 함께 검사한다. 같은 포트의 `/`에서 10개 서비스의 전체 상태와 선택한 서비스의 최근 15분 추이를, `/payment`에서 결제 상태와 사건 이력을 확인한다. 결제 상태의 원본 응답은 `/api/v1/payment-state`에 있다. [실제 정상 주문](baseline/normal-order.json)과 [실제 표본·상태](baseline/)는 첫 실행에서 확보했다.

브라우저에서 기본 화면을 열고 서비스 10개와 최근 추이를 확인한다. 정상 상태에서 시작하는 시연이라면 UP 10개와 Agent의 최신 시각을 확인한다. 최초 수집과 시계열 집계에는 여러 수집 주기가 걸릴 수 있다. 실험 스크립트와 자동 캡처 준비물은 [검증 가이드](../experiments/README.md)에 있다.

## 시연 종료

브라우저 확인과 실험이 끝난 뒤 처음 사용한 셸에서 두 포트포워딩만 종료한다.

```sh
kill "$frontend_pf" "$collector_pf"
```

새로 만든 kind 클러스터와 실험용 PVC까지 정리할 때는 같은 셸에서 이름을 확인한 뒤 `kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"`를 실행한다.

## 첫 실행의 연결 정보와 측정 시점

2026-11-24 실행에서 생성한 kind 클러스터 이름은 `boutique-e2-rdvsny`, context는 `kind-boutique-e2-rdvsny`다. 로컬에서 같은 실행을 이어갈 때는 `kubectl --kubeconfig /private/tmp/boutique-collection.rdvsNY/kubeconfig --context kind-boutique-e2-rdvsny`를 사용한다. 이 경로는 실행한 Mac의 임시 디렉터리다.

- UTC 13:45:01.682에 정상 주문 확인번호를 수신했다. [주문 결과](baseline/normal-order.json)
- UTC 13:45:00.006에 관측한 seq 12는 Ready 1, TCP 성공 0.205ms였다. 이때 Collector가 아직 배포되기 전이어서 해당 표본은 Agent 로그에 남았다. [Agent 로그 발췌](baseline/probe-observations.jsonl)
- UTC 13:47:10.005에 관측한 seq 38은 Ready 1, TCP 성공 0.308ms였다. Agent의 전송 성공, SQLite 행의 관측·수신 시각, 같은 관측 시각의 결제 UP 응답을 대조했다. [저장 행](baseline/stored-sample.json) · [상태 응답](baseline/payment-state.json)
- 단일 노드에 배치된 대상 10개 서비스와 Redis의 Pod 이름·UID·Ready 상태를 저장했다. [배치 원자료](baseline/pods.txt)

### E1 앱 컨테이너 표본

현재 노드 Agent는 자원 스냅샷에 컨테이너별 CPU 관측(`container_cpu`)과 Pod 교체를 판정할 전체 목록(`pod_inventory`)을 담는다. Pod UID와 컨테이너 이름 `server`로 kubelet Summary를 연결하고, 같은 컨테이너의 Pod spec에서 `resources.limits.cpu`를 읽는다. 증거 로그에 남기는 `kubelet_fields[].server`에는 원본 기동 시각, CPU 측정 시각, 사용량(nanocores), Pod spec 한도가 들어간다. CPU 측정 시각이 반복되면 동일한 시각으로 전송한다. CPU 사용량, 측정 시각, 한도를 확보하지 못한 필드는 null이다.

공식 배포본에서 E1 대상 `frontend/server`와 대조 `paymentservice/server`의 CPU 한도는 각각 200m(0.2코어)다. 수집과 판정의 합성 입력 예로 사용량 160,000,000 nanocores는 0.16코어이며 이 한도의 80%다. E1 Collector와 Agent를 함께 배포한 후 `GET /api/v1/cpu-state`와 `GET /api/v1/cpu-history?service_id=frontend`로 판정과 원시 측정 시각을 확인한다. [CPU 계약](../docs/resource-api.md#앱-컨테이너의-cpu)

### 단일 노드 실측 · resources-v1

전용 `kind-boutique-e2-rdvsny`의 `boutique-e2-rdvsny-control-plane`에서 확인했다. 중앙 업그레이드 전에는 Agent가 실제 통계를 읽었고 두 수신 경로가 HTTP 404를 반환했다. [업그레이드 전 통계와 전송 본문](node-agent/live/before-collector.jsonl) · [실패 응답](node-agent/live/before-collector-status.txt)

업그레이드 후 UTC 2026-11-24 14:11:27–14:11:53 구간에 최종 Agent의 Heartbeat 6건과 스냅샷 6건이 모두 HTTP 200을 받았다. 6회 × (노드 1개 + 서비스 Pod 10개)로 history의 66개 행을 재검산했다. 첫 노드 표본의 CPU는 0.154146241코어, working set은 2,047,066,112바이트였다. 첫 RX/TX 속도는 null이었다. seq 10에서는 노드 RX 39.2 B/s·TX 19.2 B/s, 결제 Pod RX 272.9444 B/s·TX 200.9444 B/s였다. 후속 latest 응답에서 노드 상태는 HEALTHY였다. [기동 후 전송 원본과 원시 필드](node-agent/live/accepted.jsonl) · [조회한 이력](node-agent/live/history.json) · [최신 조회](node-agent/live/latest.json)

```sh
python3 -B deploy/node-agent/verify-capture.py
```

검산은 관측 UTC와 Pod UID로 조회 행을 찾아 전송 필드를 대조하고, kubelet 원시 시각·카운터로 방향별 속도를 다시 계산한다. 재생성·카운터 리셋·통계 조회 오류·재전송은 단위 테스트로 검증했다. 이번 단일 노드 실측은 다중 VM E5 검증과 별개다.

## 토폴로지 자동 발견 시연

기본 배포를 마치고 [토폴로지 관측기 설치 가이드](topology/README.md)에 따라 수신 서비스에 L3 sidecar를 설치한다. 새 호출자 → frontend 관계를 시연할 때는 frontend에 설치하면 된다. `/topology`를 열면 기존 앱 10개와 최근 300초 동안 양방향 TCP 데이터가 관측된 호출 관계를 볼 수 있다. [서비스 식별과 창 경계](../docs/architecture.md#l3-서비스-식별과-방향선-만료)

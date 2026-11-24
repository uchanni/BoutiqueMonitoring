# 단일 노드 정상 주문 재현

프로젝트 루트에서 Docker 엔진, kind v0.30.0과 kubectl v1.34.x를 사용한다. 이번 실측은 Docker Desktop의 Linux/ARM64 노드 한 대에서 수행했다. kind가 없는 환경에서는 [공식 설치 안내](https://kind.sigs.k8s.io/docs/user/quick-start/#installation)의 OS·아키텍처별 바이너리와 릴리스 체크섬을 확인한다.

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
docker build -t boutique-payment-agent:local src/agent
docker build -t boutique-payment-collector:local -f deploy/collector/Dockerfile .
kind load docker-image boutique-payment-agent:local boutique-payment-collector:local --name "$cluster"
kubectl --context "$ctx" apply -f deploy/payment-agent.yaml
kubectl --context "$ctx" apply -f deploy/collector/collector.yaml
kubectl --context "$ctx" -n monitoring rollout status deploy/collector
kubectl --context "$ctx" -n monitoring rollout status deploy/payment-probe
kubectl --context "$ctx" -n monitoring get pvc
kubectl --context "$ctx" -n monitoring logs deploy/payment-probe --tail=5
```

결제 전용 Agent는 `monitoring`의 단일 복제 Deployment이며 업데이트 전략은 Recreate다. 지정 출발지 `payment-probe`에서 5초 UTC 창마다 EndpointSlice 조회와 결제 Service TCP 연결을 함께 시작한다. ServiceAccount에는 `boutique`의 EndpointSlice 목록 읽기 권한만 부여한다. 조회 오류나 명시적 Ready 조건 누락은 null로 처리한다. 같은 Pod UID가 여러 Slice에 나타나도 한 번만 센다. 정상 DNS 조회 후 새 TCP 연결의 제한시간은 1초이고, `latency_ms`는 연결 성공 시 DNS 시간을 제외한 경과 밀리초다. DNS 조회 실패는 unknown, TCP 연결 실패는 error 또는 timeout이다.

표본을 `http://collector.monitoring.svc:8000/api/v1/payment-samples`로 보내며, 전송 실패 시 같은 본문으로 한 번 재시도한다. 두 번 모두 실패한 표본은 Agent 로그에 `delivered:false`로 남는다. 단일 Collector가 PVC의 SQLite에 기록한다. 첫 구현의 수집 범위는 결제 가용성이다. 노드별 DaemonSet의 리소스 수집과 Heartbeat는 후속 단계다.

## 주문과 상태 확인

```sh
kubectl --context "$ctx" -n boutique port-forward --address 127.0.0.1 svc/frontend 18091:80 &
frontend_pf=$!
kubectl --context "$ctx" -n monitoring port-forward --address 127.0.0.1 svc/collector 18092:8000 &
collector_pf=$!
# 두 포트가 Forwarding 상태에 들어온 뒤 실행한다.
python3 -B deploy/normal_order.py --port 18091
curl -fsS http://127.0.0.1:18092/api/v1/payment-state
kill "$frontend_pf" "$collector_pf"
```

주문 스크립트는 상품 페이지부터 주문 확인까지 한 세션의 쿠키를 유지하고, 주문 완료 문구와 확인번호를 함께 검사한다. Collector 상태와 화면은 같은 포트의 `/api/v1/payment-state`와 `/`에서 확인한다. [실제 정상 주문](baseline/normal-order.json)과 [실제 표본·상태](baseline/)는 첫 실행에서 확보했다.

다음 단계 작업이 끝나 클러스터와 로컬 PVC까지 정리하려면 이름을 확인한 뒤 `kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG"`를 실행한다.

## 첫 실행의 연결 정보와 측정 시점

2026-11-24 실행에서 생성한 kind 클러스터 이름은 `boutique-e2-rdvsny`, context는 `kind-boutique-e2-rdvsny`다. 로컬에서 같은 실행을 이어갈 때는 `kubectl --kubeconfig /private/tmp/boutique-collection.rdvsNY/kubeconfig --context kind-boutique-e2-rdvsny`를 사용한다. 이 경로는 실행한 Mac의 임시 디렉터리다.

- UTC 13:45:01.682에 정상 주문 확인번호를 수신했다. [주문 결과](baseline/normal-order.json)
- UTC 13:45:00.006에 관측한 seq 12는 Ready 1, TCP 성공 0.205ms였다. 이때 Collector가 아직 배포되기 전이어서 해당 표본은 Agent 로그에 남았다. [Agent 로그 발췌](baseline/probe-observations.jsonl)
- UTC 13:47:10.005에 관측한 seq 38은 Ready 1, TCP 성공 0.308ms였다. Agent의 전송 성공, SQLite 행의 관측·수신 시각, 같은 관측 시각의 결제 UP 응답을 대조했다. [저장 행](baseline/stored-sample.json) · [상태 응답](baseline/payment-state.json)
- 단일 노드에 배치된 대상 10개 서비스와 Redis의 Pod 이름·UID·Ready 상태를 저장했다. [배치 원자료](baseline/pods.txt)

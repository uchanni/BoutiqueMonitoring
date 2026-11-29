# L3 수신 Pod의 TCP 연결 관측

`boutique-topology-agent:l3-v1`을 설치한 수신 서비스에서 출발 Pod → 수신 Pod 방향의 관계를 수집한다. 모든 10개 서비스를 관찰하려면 10곳에 설치한다. 일부 서비스에만 설치하면 해당 목적지로 들어가는 연결만 보인다.

## 무엇이 표본 한 건인가

Sidecar는 앱과 같은 네트워크 네임스페이스에서 1초마다 `ss -HntieO state established sport = :<targetPort>`를 실행한다. local endpoint가 목적지이고 peer endpoint가 출발지다. TCP 양쪽에 실제 데이터가 오가서 수신 소켓의 `bytes_received`와 `bytes_sent`가 모두 양수인 연결만 후보가 된다. ACK 개수나 접속 성공만으로 표본을 만들지 않는다. 옵션과 소켓 식별자 설명은 [iproute2 ss 매뉴얼](https://man7.org/linux/man-pages/man8/ss.8.html)에 있다.

| 수신 서비스 | 컨테이너 targetPort |
|---|---:|
| frontend, emailservice, recommendationservice | 8080 |
| paymentservice, shippingservice | 50051 |
| productcatalogservice | 3550 |
| adservice | 9555 |
| cartservice | 7070 |
| checkoutservice | 5050 |
| currencyservice | 7000 |

최초 관측 또는 같은 커널 소켓 cookie·주소·포트에서 누적 바이트가 변한 경우에만 현재 `boutique`의 Running Pod 목록을 읽는다. 출발 서비스는 Pod의 `app` 라벨에서 읽는다. 소문자 영숫자와 내부 하이픈으로 구성한 1~63자의 DNS 라벨을 허용하므로 새 호출자를 등록할 필요가 없다. 상대 주소는 출발 서비스·UID로, local 주소는 Downward API로 받은 수신 서비스·UID로 확인한다. 종료 중인 Pod, hostNetwork, 주소 중복·누락, 동일 UID, monitoring 출발지, loadgenerator 및 Redis는 제외한다. checkout Pod의 연결 전용 path-probe는 앱과 출발 주소가 같아도 양방향 데이터 조건에서 제외된다. 관측기의 Collector 송신은 local 포트가 수신 서비스 targetPort와 다르다.

유효한 peer가 있을 때 `POST /api/v1/topology/observations`로 보낸다. `observed_at`은 소켓을 읽은 UTC 시각이고 바이트 값은 소켓 수명 전체의 누적값이다. 관측기를 시작할 때 이미 열린 연결의 최초 표본에는 시작 전 바이트도 들어갈 수 있다. 이후 유휴 연결은 시간 창을 연장하지 않는다. 데이터에는 gRPC 연결의 제어 프레임도 들어갈 수 있다. 표본 수로 주문·RPC 횟수나 개별 호출 시각을 판정할 수 없고, 수집 주기 안에 닫힌 짧은 연결도 놓칠 수 있다. API 조회 실패 시 해당 틱을 폐기한다. Collector 전송 오류는 동일 본문·시각으로 한 번 재시도하고, 두 번 모두 실패하면 로그에 남긴다.

상품 조회 probe를 켠 배포에서는 수동 주문 전에도 frontend가 장바구니·상품 카탈로그 등을 호출한다. 주문 전후를 비교할 때는 각 창의 실제 화살표와 관측량을 기록한다. 과거 L1 증빙의 주문 전 0개는 그때의 트래픽 조건에서 얻은 값이다.

## 이미지와 설치

프로젝트 루트에서 실행한다. 전용 클러스터의 v0.10.7 앱이 `boutique`, L3 Collector가 `monitoring/collector:8000`에 준비되어야 한다. 스크립트의 첫 인자로 해당 클러스터의 context를 명시한다.

```sh
docker build -f src/agent/Dockerfile.topology -t boutique-topology-agent:l3-v1 src/agent
python3 -B -m unittest discover -s src/agent -p 'test_topology_agent.py' -v
deploy/topology/smoke.sh
```

kind에서는 클러스터를 만든 동일한 Docker context에서 이미지를 로드한다.

```sh
kind load docker-image boutique-topology-agent:l3-v1 --name "$cluster"
deploy/topology/install.sh "$ctx" --all
```

E5에서는 기존 Lima 인프라의 `LIMA_HOME`과 VM에 읽기 전용으로 공유된 호스트 경로 `E5_IMAGES`를 사용한다. ARM64로 빌드된 이미지를 모든 예약 가능 노드로 반입한다.

```sh
docker save --platform linux/arm64 -o "$E5_IMAGES/topology-l3-arm64.tar" boutique-topology-agent:l3-v1
for node in e5-server e5-worker-a e5-worker-b; do
  limactl shell --workdir / "$node" -- sudo k3s ctr -n k8s.io images import \
    --platform linux/arm64 "$E5_IMAGES/topology-l3-arm64.tar"
done
deploy/topology/install.sh "$ctx" --all
```

부분 설치 예는 `deploy/topology/install.sh "$ctx" paymentservice shippingservice`다. 스크립트는 앱 Deployment의 기존 `server` 이미지, 환경변수, 노드 배치, checkout의 `path-probe`를 보존하는 strategic merge patch를 적용한다. 선택한 Deployment의 롤아웃으로 Pod UID는 바뀐다. 메모리 요청량은 sidecar당 24 MiB, CPU 요청량은 5m이다.

Sidecar는 UID 65532, 읽기 전용 root filesystem, RuntimeDefault seccomp 및 모든 capability 제거로 동작한다. 선택한 앱의 기존 ServiceAccount에 `boutique` Pod의 `list`만 바인딩한다. API는 해당 네임스페이스의 Running Pod를 반환한다. 자동 token 마운트를 끄고 관측기에만 API용 단기 토큰과 CA를 마운트한다. 기존 앱이 별도로 자동 마운트된 API 토큰에 의존하는 사용자 정의 배포라면 패치 전 확인한다. 스크립트는 기존 Pod 교체 후 RoleBinding을 적용하므로 첫 설치의 롤아웃 중 API 조회가 일시적으로 403을 낼 수 있다.

```sh
kubectl --context "$ctx" -n boutique logs deploy/paymentservice -c topology-observer --tail=20
kubectl --context "$ctx" -n monitoring port-forward svc/collector 18000:8000
# 별도 셸. 정상 주문 전후 같은 end에 대해 창과 원자료를 대조한다.
curl -fsS 'http://127.0.0.1:18000/api/v1/topology'
curl -fsS 'http://127.0.0.1:18000/api/v1/topology/observations'
```

## 분리된 Linux 소켓 실측

2026-11-26 09:06:01 UTC, Docker Desktop ARM64에서 UID 1000 앱과 UID 65532 관측기를 서로 다른 컨테이너로 실행했다. 두 컨테이너는 외부망이 없는 하나의 네트워크 공간을 공유했다. 관측기의 유효 capability는 0이었다. TCP와 커널 바이트 값은 실측했고, Pod 목록과 Collector 수신 함수는 테스트 대역을 사용했다. `deploy/topology/smoke.sh`로 같은 검사를 반복할 수 있다.

| 같은 수신 포트 50051에서 본 입력 | 결과 |
|---|---|
| `127.0.0.2:41101 → 127.0.0.3:50051`, 요청 29 B·응답 13 B | `checkoutservice → paymentservice`, 수신 29 B·송신 13 B 한 건 |
| 동일 연결에서 바이트 변화 없음 | 추가 보고 0건 |
| 동일 연결에 요청 데이터 4 B 추가 | 누적 수신 33 B·송신 13 B 한 건 |
| 연결 성공 후 payload 0 B인 대조 연결 | 0건 |
| 요청 7 B만 있고 응답 0 B인 연결 | 0건 |
| Pod 목록에 없는 출발지의 요청 11 B·응답 3 B | 0건 |

## 실제 주문으로 화면과 API 검증

[기본 배포 가이드](../README.md)의 frontend(18091)와 Collector(18092) 포트포워딩을 열고 위 설치 절차를 마친 뒤, Chrome이 설치된 호스트의 프로젝트 루트에서 실행한다. `--out`에는 새 디렉터리를 지정한다.

```sh
npm ci
node experiments/capture_topology.cjs --url http://127.0.0.1:18092 --frontend-port 18091 --out /tmp/boutique-l1-capture
```

스크립트는 같은 브라우저 탭에서 주문 전 화면을 저장하고, frontend를 통해 주문한 뒤 체크아웃→결제와 frontend→체크아웃의 새 관측을 기다린다. 그 시점의 화면과 5분 창의 방향 그래프·원자료를 함께 저장한다. [실측 화면과 원자료](../../evidence/bonus/l1-live-01/README.md)

체크아웃 → 결제의 품질을 함께 보려면 [두 경로 probe의 배포](../paths/README.md)를 확인한다. 정상 주문 후 `/topology`에 해당 화살표가 생기면, 상단의 독립 결제 상태와 우측의 체크아웃 경로 품질을 같은 시각에 읽을 수 있다. E5에서 수행한 두 실험은 각각 정상·주입·복구 화면과 원자료를 보관한다. [L2 시연 및 검산 절차](../../evidence/bonus/l2-live-01/README.md)

# E5 다중 VM 인프라

전용 호스트 디렉터리 `/private/tmp/boutique-e5`에 VM, 도구, kubeconfig를 둔다. 아래 명령은 프로젝트 루트의 셸 기준이다. 이 경로의 kubeconfig와 VM 접근 키는 로컬 파일로만 사용한다.

```sh
export E5_STATE=/private/tmp/boutique-e5
export LIMA_HOME="$E5_STATE/vms"
export PATH="$E5_STATE/lima/bin:$PATH"
export KUBECONFIG="$E5_STATE/kubeconfig"
ctx=e5-boutique
limactl list
limactl shell --workdir / e5-server -- uname -a
kubectl --context "$ctx" get nodes -o wide
```

기동 중인 E5 환경에서 아래 명령으로 10개 서비스의 현재 상태와 그 근거를 한 번에 읽을 수 있다. [요약 API 계약](../../docs/service-summary-api.md)

```sh
kubectl --context "$ctx" get --raw \
  /api/v1/namespaces/monitoring/services/collector/proxy/api/v1/services/summary | python3 -m json.tool
```

아래 포트 포워딩을 실행한 뒤 `http://127.0.0.1:13894/`에서 10개 서비스의 상태를 확인한다. E5 워커 사건은 같은 주소의 `/resources?node=e5-worker-b`에서 확인한다. 포트 포워딩은 Ctrl+C로 종료한다.

```sh
kubectl --context "$ctx" -n monitoring port-forward --address 127.0.0.1 service/collector 13894:8000
```

생성한 VM은 e5-server(2 vCPU, 3 GiB), e5-worker-a(2 vCPU, 3 GiB), e5-worker-b(2 vCPU, 2 GiB)다. 작업용 Lima 홈을 분리하고, Apple Virtualization Framework의 ARM64 게스트에 Rosetta binfmt를 설정한다. 앱 이미지 반입 디렉터리 `/private/tmp/boutique-e5-master.wRkJKo`는 각 게스트에서 같은 경로로 읽기 전용 공유한다. 전용 VM 사이의 k3s 통신은 vzNAT 보조 NIC `e5net`을 사용한다.

세 노드 모두 k3s v1.34.1+k3s1 Ready다. API 서버는 `https://192.168.64.2:6443`, 전용 context는 `e5-boutique`다. 노드 주소는 e5-server `192.168.64.2`, e5-worker-a `192.168.64.3`, e5-worker-b `192.168.64.4`다. 각 게스트에서 서로 다른 Linux boot ID, 읽기 전용 공유, Rosetta를 통한 Linux/amd64 실행을 확인했다. 두 워커에서 서버의 CoreDNS Pod로 VXLAN을 통해 HTTP 200을 확인했다.

기존 node-agent는 Node IP에 접속하며 TLS server name에는 Node 이름을 사용한다. 세 kubelet의 공개 인증서 체인과 해당 이름을 검증한 파일이 `$E5_STATE/kubelet-ca/{e5-server,e5-worker-a,e5-worker-b}.crt`에 있다. 아래 `apply.sh`가 공개 CA를 `monitoring/node-agent-serving-ca`에 설치한다.

실험 실행기는 전용 Lima 홈에서 `e5-worker-b`를 중지하고 같은 VM을 다시 시작한다. Collector는 서버 노드에 고정하고 결제 Pod는 해당 워커를 선호하도록 배치한다. 전용 워커에는 taint를 설정해 다른 쇼핑몰 앱의 배치를 제한한다. 첫 Pod 배치 시 서버의 `local-path` 볼륨이 Collector에 바인딩된다. [실험 실행과 결과 재검산](../../experiments/README.md#e5--다중-vm-워커의-관측-단절)

## 빈 전용 디렉터리에서 재현

Apple Silicon, macOS Virtualization Framework, Linux용 Rosetta, 호스트의 Docker·kubectl·OpenSSL·Python 3가 필요하다. 현재 호스트의 `sysctl -n net.inet.ip.forwarding`은 1이다. 이 호스트의 vzNAT에서는 피어 IP에 대한 직접 ARP가 실패해, 각 게스트에서 **다른 두 VM의 IP에만** vzNAT 게이트웨이를 경유하는 /32 경로를 사용한다. `e5-vm-routes.service`가 부팅할 때 경로를 설치한다. Flannel은 이 경로 위에서 VXLAN을 사용한다. 재현 환경에서는 이 조건과 워커에서 CoreDNS Pod까지의 통신을 확인한다.

```sh
export E5_STATE=$(mktemp -d /private/tmp/boutique-e5-repro.XXXXXX)
export E5_IMAGES=$(mktemp -d /private/tmp/boutique-e5-images.XXXXXX)
deploy/e5/workloads/build-images.sh
sh deploy/e5/fetch-assets.sh "$E5_STATE"
python3 -B deploy/e5/create-vms.py --state "$E5_STATE" --app-images "$E5_IMAGES" \
  --image "$E5_STATE/debian-12-genericcloud-arm64.qcow2" \
  --digest sha512:32d67577a3d5631839edb684da1c3b28018c3660285a73368b047321cc530a49f205b042373ff8b5852f6a43df2342014b1dbb260b7cd1289e44a367e699b9b0
python3 -B deploy/e5/bootstrap-k3s.py --state "$E5_STATE"
export LIMA_HOME="$E5_STATE/vms" KUBECONFIG="$E5_STATE/kubeconfig"
export PATH="$E5_STATE/lima/bin:$PATH"
export E5_CONTEXT=e5-boutique E5_SERVER=e5-server E5_TARGET=e5-worker-b
export E5_KUBELET_CA_DIR="$E5_STATE/kubelet-ca"
kubectl --context e5-boutique get nodes -o wide
deploy/e5/workloads/import-images.sh
deploy/e5/workloads/apply.sh
```

도구·이미지 버전은 Lima v1.2.1, Debian 12 genericcloud ARM64 빌드 20261117-2665, k3s v1.34.1+k3s1이다. 다운로드 파일은 고정된 체크섬과 대조한다. 게스트의 k3s는 systemd로 관리하며, K3s 자체 애드온 이미지도 다운로드 묶음에서 반입한다. DHCP 주소가 달라진 새 환경에서는 스크립트가 실제 주소를 조회해 구성한다. [Lima VZ NAT](https://lima-vm.io/docs/config/network/vznat/) · [k3s 설치 요구사항](https://docs.k3s.io/installation/requirements)

### 장바구니 컨테이너 메모리

E5 배포는 `cartservice/server`의 메모리 요청량을 128Mi, 한도를 256Mi로 설정한다. 종전 128Mi 한도에서 컨테이너가 OOM으로 종료되면서 frontend의 장바구니 조회가 HTTP 500을 반환한 실측에 따른 설정이다. 이미 운영 중인 E5 클러스터에 이 변경만 적용할 때는 다음 명령을 사용한다. checkout과 Redis를 포함한 다른 Deployment는 별도로 롤아웃할 필요가 없다. [E5 패치](workloads/cartservice-memory.patch.yaml)

```sh
kubectl --context e5-boutique --kubeconfig "$KUBECONFIG" -n boutique patch deployment/cartservice \
  --type strategic --patch-file deploy/e5/workloads/cartservice-memory.patch.yaml
kubectl --context e5-boutique --kubeconfig "$KUBECONFIG" -n boutique rollout status deployment/cartservice
```

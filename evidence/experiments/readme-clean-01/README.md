# 새 kind 클러스터에서 README 재현

**최종 검증 통과 · 커밋 `880a76bc36411bb152eb6e932d7f299256332757`.** 2026-11-26에 빈 디렉터리에서 `git archive 880a76b`를 풀고, 새 kubeconfig와 새 kind 클러스터 `boutique-e2-qy2sxi`를 생성했다. 이 커밋의 [배포 순서](../../../deploy/README.md)에 따라 쇼핑몰 Deployment가 모두 Available이 된 뒤 Collector·독립 probe, 두 경로 probe, 노드 DaemonSet을 배포했다. Collector 태그는 `boutique-payment-collector:incidents-v2`였다. 로컬 Docker 빌드 캐시와 설치된 Chrome을 사용했다. [설치 명령과 결과](final/install.txt) · [호스트 환경](environment.txt)

| 확인 항목 | 새 클러스터에서 확인한 결과 |
|---|---|
| 빌드·배포 | Agent 테스트 26개 통과. `npm ci`로 Playwright 1.62.1 설치. 앱 10개와 Redis Ready, Collector PVC Bound, 노드 Agent 1/1. 실행 중 Collector 컨테이너에서 읽은 소스·HTML 17개의 SHA-256이 추출한 커밋과 일치했다. [이미지·Pod UID](final/pods.json) · [배포 소스 해시](final/served-files.json) |
| 정상 주문 | 홈·상품·장바구니·checkout 모두 HTTP 200. 09:11:51.705 UTC에 확인번호 `6ab8111e-e979-11f1-8069-564d50de0b2e`를 받았다. [주문 응답](final/order.json) |
| 상태와 자원 | 서비스 10개 UP, 결제 UP, 노드 HEALTHY, 두 결제 경로 NORMAL. 자원 11행 중 서비스 Pod 10개의 UID를 실제 Pod 목록과 대조했다. [조회 원문](final/api.json) |
| 기본 화면 | 같은 탭의 두 요약 응답(09:11:53.012 → 09:11:58.009 UTC)에서 서비스 10개가 모두 UP이었고, 각 서비스의 표본 ID와 관측 시각이 전진했다. 1440×900에서 현황 10행, 결제 차트 4개와 현재·최근 사건 카드가 보였다. 두 카드는 각각 0건이었다. [스크린샷](final/overview.png) · [응답·DOM·PNG 해시](final/capture.json) |
| 차트 | 네 차트의 15개 구간을 각각 추이 API와 대조했다. 마지막 구간의 화면 값은 CPU 0.006881코어, 메모리 61.22MiB, 성공 지연 p95 7.27ms, Timeout 0건이었다. 배포 전 구간은 결측으로 표시됐다. [브라우저 검증 코드](verify-screen.cjs) |
| 정리 | 18091·18092 포트포워드를 끝내고 두 포트의 연결 종료를 확인했다. 09:12:29 UTC에 전용 kind 삭제를 확인했으며 기존 `boutique-e2-rdvsny`는 running이었다. [포트 종료](final/ports.json) · [클러스터 삭제 전후 목록](final/cleanup.txt) |

최종 확인은 저장소의 [실험 가이드](../../../experiments/README.md)대로 Playwright를 설치한 뒤 수행했다. 아래는 제출한 증거를 같은 방식으로 다시 촬영하는 명령이다. 출력 디렉터리는 먼저 만들고 `$source`에 추출한 소스 경로를 지정한다. [실측 당시 주문·포트·화면 확인 명령](final/observe.txt)

```sh
node evidence/experiments/readme-clean-01/verify-screen.cjs "$source" http://127.0.0.1:18092/ "$output"
```

이번 확인은 정상 설치와 관측에 한정된다. 별도 장애 주입이나 토폴로지 관측은 실행 범위 밖이다.

## 예비 실행 · d623491

2026-11-26에 제출 커밋 `d62349188a733f4fbdbf73b278875a275125ee3a`를 `git archive`로 빈 디렉터리에 풀었다. 새 단일 노드 클러스터 `boutique-readme-6kte3v`와 전용 kubeconfig를 만들었다. Docker Desktop에는 CPU 10개, 메모리 7.65GiB가 설정돼 있었고 생성 전 가용 메모리는 약 3.07GiB였다. 기존 과제 kind 클러스터는 `boutique-e2-rdvsny`였다. [환경과 버전](environment.txt)

### 예비 실행 실측

| 확인 항목 | 결과 |
|---|---|
| 배포 | 대상 10개 앱과 Redis 각각 1/1 Ready, loadgenerator 0/0. Collector·독립 probe 1/1, node-agent 1/1, Collector PVC Bound. [배포 상태](baseline/rollout.txt) · [이미지와 Pod UID](baseline/pods.json) |
| 노드와 통신 | 노드 Heartbeat HEALTHY, 리소스 11행(노드 1, 서비스 Pod 10). 동일 결제 포트에 대한 checkoutservice·payment-probe 두 경로가 NORMAL이었다. [실제 API 응답](baseline/api.json) |
| 사용자 주문 | 홈·상품·장바구니·결제 모두 HTTP 200. 09:02:46.272 UTC에 확인번호 `254d82b0-e978-11f1-9fb8-325ac1e99e5e`를 받았다. [주문 응답](baseline/order.json) |
| 기본 화면 | 같은 탭에서 09:02:47.886, 09:02:52.894 UTC에 받은 요약이 모두 10 UP이었다. 열 서비스 표본 ID가 모두 전진했다. Chrome 158의 1440×900 화면과 서비스별 DOM 상태를 실제 응답과 대조했다. [기본 화면](baseline/screen/overview.png) · [응답·좌표·해시](baseline/screen/capture.json) |

Docker 이미지 빌드 캐시와 이미 설치된 Chrome을 사용했다. 앱은 고정 릴리스 v0.10.7을 새 노드의 kubelet이 직접 가져왔다. 앱이 Ready가 되는 동안 모니터 구성도 적용했다. 이 때문에 최초 정상 화면에는 준비 중 열렸다 복구된 사건 8건이 남아 있다. 촬영 시점의 열린 사건은 0건이었다. 새 클러스터라 최근 15분 중 배포 전 구간은 결측이다.

### 예비 실행 명령

아래에서 `cluster`는 이 실행 전용 이름, `KUBECONFIG`는 새 임시 디렉터리의 파일이다. `kind`는 v0.30.0 바이너리였고 Docker context는 `desktop-linux`였다. 명령은 추출한 커밋의 루트에서 수행했다.

```sh
kind create cluster --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 150s
ctx="kind-$cluster"
kubectl --context "$ctx" apply -k deploy/boutique
python3 -B -m unittest discover -s src/agent -q
docker build -t boutique-payment-agent:summary-v1 src/agent
docker build -t boutique-payment-collector:incidents-v2 -f deploy/collector/Dockerfile .
docker build -t boutique-node-agent:e1-v1 -f src/agent/Dockerfile.node src/agent
docker build -t boutique-path-agent:e3-v1 -f src/agent/Dockerfile.path src/agent
kind load docker-image boutique-payment-agent:summary-v1 boutique-payment-collector:incidents-v2 boutique-node-agent:e1-v1 boutique-path-agent:e3-v1 --name "$cluster"
kubectl --context "$ctx" apply -f deploy/payment-agent.yaml
kubectl --context "$ctx" apply -f deploy/collector/collector.yaml
python3 -B deploy/node-agent/kind-serving-ca.py --cluster "$cluster" --kubeconfig "$KUBECONFIG"
kubectl --context "$ctx" apply -f deploy/node-agent/agent.yaml
kubectl --context "$ctx" -n monitoring patch deployment/payment-probe --type=strategic --patch-file deploy/paths/sidecar.patch.yaml
kubectl --context "$ctx" -n boutique patch deployment/checkoutservice --type=strategic --patch-file deploy/paths/sidecar.patch.yaml
kubectl --context "$ctx" -n boutique wait --for=condition=Available deploy -l 'app!=loadgenerator' --timeout=60s
```

Agent 단위 테스트는 26개가 통과했다. 포트 충돌을 피하기 위해 frontend와 Collector 각각에 빈 루프백 포트를 할당해 `kubectl port-forward`를 사용했다. 같은 frontend 포트로 `python3 -B deploy/normal_order.py --port "$frontend_port"`를 실행했고 Collector 포트에서 `node experiments/verify_overview.cjs --url "http://127.0.0.1:$collector_port/" --out "$output/screen"`을 실행했다. 최초 설치의 Playwright 1.62.1은 빈 임시 디렉터리에 npm으로 설치했다. 캡처 도구의 고정 환경명 E5는 실제 관측 환경인 kind로 증거 메타데이터에서 정정했다. 응답 본문·시각·PNG 해시는 캡처 출력값이다.

예비 실행 클러스터의 삭제 전후 목록도 보존했다. [정리 기록](baseline/cleanup.txt)

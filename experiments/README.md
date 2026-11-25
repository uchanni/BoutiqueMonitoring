# E3 실험 재현

저장된 `e3-live-01`은 프로젝트 루트에서 아래 명령으로 검산한다. Python 3 표준 라이브러리만 필요하다. 실행에 쓰인 원시 표본과 두 Agent 로그, 사건 ID, 주문 영수증, 화면 해시와 15분 p95가 일치하는지 확인한다.

```sh
python3 -B experiments/verify_e3.py evidence/experiments/e3-live-01
```

## 전용 kind에서 다시 측정하기

[배포 가이드](../deploy/README.md)의 Online Boutique, E3 Collector와 checkoutservice·payment-probe의 두 path-probe가 Ready여야 한다. 호스트에는 해당 로컬 Docker Engine에 연결할 Docker CLI, kubectl, Python 3, Node.js 20 이상, Playwright, Chrome이 필요하다. 노드에는 tc, crictl, timeout 및 PRIO·NETEM·CLS_U32가 필요하다. `--check-only`는 클러스터와 로컬 node의 매핑, checkout Pod UID·CRI netns inode, payment ClusterIP·포트, 초기 qdisc와 커널 설정을 읽는다.

```sh
export KUBECONFIG=/path/to/dedicated-kind-kubeconfig
export E3_CONTEXT=kind-boutique-e2-rdvsny
export DOCKER_CONTEXT=desktop-linux
python3 -B experiments/run_e3.py e3-live-02 --check-only
python3 -B experiments/run_e3.py e3-live-02 --frontend-port 12891 --collector-port 12892
python3 -B experiments/verify_e3.py evidence/experiments/e3-live-02
```

전용 로컬 환경에 맞게 kubeconfig와 두 context를 설정한다. CLI의 `--kubeconfig`, `--context`, `--docker-context`로도 지정할 수 있다. 사용 중인 포트는 빈 루프백 포트로 바꾼다. 새 실행 ID는 `e3-live-NN` 형식이다.

실행기는 먼저 실제 주문, 30초의 정상 대조, 정상 화면을 확보한다. 이어 checkout Pod의 eth0에서 결제 ClusterIP TCP 50051 방향에만 350ms 지연을 걸고 실제 주문, 두 경로의 지연, 경고, 큐 카운터를 기록한다. 노드 안의 유지 타이머는 110초이며, 실행기가 입력을 닫으면 즉시 이 실험의 root qdisc를 제거한다. 실행기는 원래 qdisc로 돌아왔는지 확인한 뒤 같은 사건의 복구와 주문 영수증을 수집한다. 다른 qdisc가 이미 설정된 환경에서는 사전 확인에서 멈춘다. 전용 Pod에 평소 부하가 있으면 준비 주문과 대조값도 함께 살핀다.

실측 JSON은 `evidence/experiments/<실행 ID>/`, PNG와 대응 API 응답은 `evidence/dashboard/<실행 ID>/`에 저장된다. 쿠버네티스 재배포나 재기동 없이 제출 자료를 확인할 때는 첫 번째 검산 명령을 사용한다. [첫 실행의 사전 기준](../evidence/experiments/e3-live-01/criteria.md) · [실제 결과](../reports/experiments.md#e3--체크아웃에서-결제로-가는-tcp-연결-지연)

## E4 · 결제 경로 실패와 복구

제출된 실측은 오프라인으로 검산한다. 두 Agent 로그, Collector가 실제 판정에 쓴 표본 5개, 주문별 HTTP 결과, 화면의 15분 시도 수·Timeout·p95, 결제 UP 및 qdisc 원복 기록을 함께 확인한다.

```sh
python3 -B experiments/verify_e4.py evidence/experiments/e4-live-01
```

새 실험은 [E4 Collector·화면과 두 probe](../deploy/README.md)를 배포한 전용 로컬 kind에서 실행한다. 위에 적은 Python·Docker CLI·kubectl·브라우저 환경이 필요하다. 아래 kubeconfig 경로와 두 context를 실제 환경에 맞춘다. 이번 실측의 Kubernetes context는 `kind-boutique-e2-rdvsny`였다.

```sh
export KUBECONFIG=/path/to/dedicated-kind-kubeconfig
export DOCKER_CONTEXT=desktop-linux
export E4_CONTEXT=kind-YOUR-BOUTIQUE-CLUSTER
python3 -B experiments/run_e4.py e4-live-02 --check-only
python3 -B experiments/run_e4.py e4-live-02 --frontend-port 12891 --collector-port 12892
python3 -B experiments/verify_e4.py evidence/experiments/e4-live-02
```

준비 주문과 두 probe의 정상 상태를 먼저 확인한다. 실행기는 checkout Pod의 결제 Service TCP 50051 출력 큐에만 유한한 패킷 손실을 한 번 적용한다. 노드 타이머 상한은 110초이며 실행기 입력이 닫히면 해당 큐를 해제한다. `queue-restored.json`에서 기본 qdisc와 빈 필터를 확인한다. 결과는 `evidence/experiments/<실행 ID>/`, 세 화면은 `evidence/dashboard/<실행 ID>/`에 저장한다. 타임라인이 생긴 실행 ID는 재사용할 수 없다.

`failure-order.json`은 HTTP 오류에 상태 코드를 기록한다. 클라이언트가 응답 마감시간을 넘기면 `client_timeout`과 해당 요청 경로를 기록한다. 서버가 이후 기록한 응답은 frontend 주문 로그의 요청 ID로 별도 확인한다. 팀의 실측 기준과 이번 실행의 준비 주문 실패는 [E4 결과](../reports/experiments.md#e4--체크아웃에서-결제로-가는-tcp-연결-실패)에 있다.

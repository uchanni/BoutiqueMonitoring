# 실험 재현과 결과 검산

저장된 E1–E5 기본 화면과 원표본은 저장소 루트에서 아래 명령으로 대조한다. Python 3.11 이상이 필요하다.

```sh
python3 -B experiments/verify_cpu_overview.py evidence/dashboard/cpu-overview-live-02
python3 -B experiments/verify_payment_incident.py evidence/dashboard/payment-incident-live-01
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-delay-overview-live-01
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-failure-overview-live-01
python3 -B experiments/verify_node_stop_overview.py evidence/dashboard/node-stop-overview-live-01
```

새 브라우저 화면을 촬영할 때는 Node.js 20 이상과 Chrome을 사용한다. 저장소 루트에서 `npm ci`로 Playwright를 설치한다. Chrome이 없는 실험 호스트에서는 `npx playwright install chrome`으로 설치할 수 있다. VM 실험의 두 터미널에는 [E5 배포 가이드](../deploy/e5/README.md)에서 생성한 같은 `E5_STATE`와 `KUBECONFIG`를 설정한다.

## frontend CPU 경고 중 Pod 교체

저장한 정상·경고·교체 종료 화면과 CPU 표본, Pod 목록을 대조하려면 다음 명령을 실행한다.

```sh
python3 -B experiments/verify_cpu_replacement.py evidence/experiments/cpu-pod-replacement-live-01
```

새 실험은 [단일 노드 배포 절차](../deploy/README.md)의 클러스터 이름을 `boutique-cpu-lifecycle`로 지정하고 앱, Collector, 가용성·상품 probe, 노드 Agent까지 배포한다. Chrome과 Playwright, ApacheBench(`ab`)가 필요하다. 아래 두 명령은 같은 kubeconfig를 사용하는 별도 터미널에서 실행한다. 실행기는 원래 frontend Pod에 부하를 보내고 경고 화면을 확보하면 그 Deployment를 한 번 rolling restart한다. `--out`에는 새 디렉터리를 지정한다.

```sh
kubectl --context kind-boutique-cpu-lifecycle -n monitoring port-forward --address 127.0.0.1 svc/collector 13894:8000
python3 -B experiments/run_cpu_replacement.py --kubeconfig "$KUBECONFIG" --out /tmp/cpu-replacement-run
```

## 장애 주입 없는 30분 상품 조회

[실측 보고서와 원자료](../evidence/experiments/normal-30m-live-01/README.md)는 아래 명령으로 오프라인에서 검산한다. 첫 명령은 Collector 표본과 같은 시점의 상품·요약 API를, 두 번째 명령은 실제 브라우저의 API 응답·화면·PNG를 대조한다.

```sh
run=evidence/experiments/normal-30m-live-01
python3 -B experiments/analyze_normal_window.py "$run" --verify
node experiments/capture_normal_overview.cjs --verify "$run/ui"
```

새 실행에는 전용 E5의 frontend(13911→80)와 Collector(13894→8000)에 루프백 포트포워딩을 연다. 두 셸에 같은 새 출력 디렉터리 `run`과 E5 kubeconfig `KUBECONFIG`를 지정한다. 첫 셸에서 다음을 실행한다.

```sh
python3 -B experiments/record_window_deployment.py before "$run" --kubeconfig "$KUBECONFIG"
python3 -B experiments/run_normal_window.py --out "$run" --frontend http://127.0.0.1:13911 --collector http://127.0.0.1:13894
```

첫 셸이 UTC 시작·종료 시각을 출력하면 두 번째 셸에서 즉시 브라우저와 Kubernetes 관측을 시작한다.

```sh
start=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["start"])' "$run/window.json")
end=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["end"])' "$run/window.json")
python3 -B experiments/record_window_deployment.py observe "$run" --kubeconfig "$KUBECONFIG" &
node experiments/capture_normal_overview.cjs --url http://127.0.0.1:13894 --start "$start" --end "$end" --out "$run/ui"
python3 -B experiments/record_window_deployment.py after "$run" --kubeconfig "$KUBECONFIG"
sleep 35
kubectl --kubeconfig "$KUBECONFIG" --context e5-boutique -n monitoring exec -i deployment/collector \
  -- python -B - "$start" "$end" < experiments/export_normal_window.py > "$run/collector.json"
python3 -B experiments/analyze_normal_window.py "$run" > "$run/analysis.json"
```

상품 카드가 포함된 새 배포본에서는 같은 폴더에서 다음 두 명령을 추가로 실행한다. 검산기는 DB의 원표본으로 각 화면 시각의 최신 상태와 5분 실패 집계를 재구성한다. 독립 상품 요청을 완료했을 때 이미 보이던 화면과 동시 요청한 요약 API를 각각 비교한다.

```sh
python3 -B experiments/verify_product_window.py "$run"
python3 -B experiments/verify_product_window.py "$run" --verify
```

`--fetch-missing`은 같은 Collector가 연결되어 있을 때 누락된 동시 요약 시각의 상품 판정을 재조회한다. 이 옵션을 첫 번째 상품 검산 명령에 붙이면 외부 요청 완료 시각을 기준으로 `retrospective.json`을 저장한다. 사후 판정은 실제 화면 분모에서 제외한다. [상품 카드 재검증 결과](../evidence/experiments/product-30m-live-01/README.md)

35초는 종료 경계 바로 다음 표본과 뒤늦은 전송을 읽기 위한 대기다. 그래프는 Matplotlib를 설치한 Python으로 `python3 experiments/plot_normal_window.py "$run"`을 실행해 다시 그릴 수 있다.

## E3 실험 재현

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

## E5 · 다중 VM 워커의 관측 단절

서버 1대와 워커 2대를 새 전용 Lima 홈에 구성하고 쇼핑몰·Collector·노드 Agent를 배포한다. `e5-worker-b`에 결제 Pod가 있고 Collector와 DB 볼륨은 다른 노드에서 동작해야 한다. 실험기는 각 게스트의 machine-id와 Kubernetes Node의 machineID를 대조한다. [배포 환경](../deploy/e5/README.md) · [판정 기준](../evidence/experiments/e5-live-01/criteria.md)

```sh
python3 experiments/run_e5.py e5-live-02 --state "$E5_STATE" --context "$E5_CONTEXT" --kubeconfig "$KUBECONFIG" --check-only
python3 experiments/run_e5.py e5-live-02 --state "$E5_STATE" --context "$E5_CONTEXT" --kubeconfig "$KUBECONFIG"
python3 experiments/verify_e5.py evidence/experiments/e5-live-02
```

`--check-only`는 세 VM과 노드의 식별자를 읽는다. 다음 명령은 정상 주문·30초 대조와 정상 화면을 확보한 뒤 지정 워커를 중지하고 복귀시킨다. 모든 VM은 실험 종료 후 기동 상태로 남는다. 기본 로컬 포트는 frontend 13891과 Collector 13892이며 CLI 옵션으로 바꿀 수 있다. 실측 자료에는 세 단계의 Pod UID·노드·EndpointSlice·결제 상태, Heartbeat 수신 이력, 하이퍼바이저 전원 상태, 주문 시도별 HTTP 결과, 화면과 원시 응답이 있다. 원자료는 실행 ID가 붙은 실험 디렉터리와 대시보드 디렉터리로 모인다.

임시 DB의 규칙 검증은 Collector 테스트 의존성을 설치한 환경에서 `python3 -m unittest experiments.test_e5_contract`로 실행한다. 이 테스트는 20초 만료, 서로 다른 두 유효 Heartbeat의 복구, 중복·이전 기동 표본 배제, 장애 당시 Pod UID 보존을 확인한다.

첫 주문 관측 창에서 성공을 확인하지 못하면 해당 창의 원자료를 보존한다. 같은 실행을 연장할 때 아래 명령은 워커 복귀 후 20분까지 검증 주문과 상태 조회만 수행한다. 대조 시 `recovered-order.json`은 첫 창의 결과, `extended-order.json`은 연장 창의 결과다. 두 창의 시작·종료 및 조회 간격은 타임라인과 각각의 observations 파일에 있다.

```sh
python3 experiments/extend_e5.py e5-live-02 --state "$E5_STATE" --context "$E5_CONTEXT" --kubeconfig "$KUBECONFIG"
python3 experiments/verify_e5.py evidence/experiments/e5-live-02
```

## 기본 화면의 서비스 상태 검증

프로젝트 루트에서 Chrome과 Playwright를 사용해 실행한다. 합성 모드는 실제 화면 HTML에 10개 서비스의 응답을 공급해 네 상태, 전부 UNKNOWN인 경우, HTTP 503 후 자동 재연결, 360px 너비에서의 가로 넘침을 검사한다.

```sh
node experiments/verify_overview.cjs --synthetic
```

배포한 Collector에 포트를 연결한 뒤 새 출력 디렉터리를 지정한다. 실측 모드는 1440×900 화면의 서비스 이름·상태 10쌍과 집계 4개를 페이지가 직접 받은 요약 응답과 대조한다. 갱신 시각과 서비스별 마지막 관측 시각, 스크롤 없이 읽을 수 있는 좌표를 확인한 뒤 PNG와 응답 원문·화면 좌표·해시를 담은 JSON을 함께 저장한다.

```sh
node experiments/verify_overview.cjs --url http://127.0.0.1:18092 --out evidence/dashboard/overview-live-02
```

## 선택 서비스의 15분 추이

합성 브라우저 검증은 서비스 행과 선택 메뉴를 번갈아 조작한다. 응답 순서를 바꾼 경우와 503 오류 후 복구, 360px 너비, 원값이 0인 막대와 결측 공백, 15행 상세표를 확인한다. 실측 검증은 첫 선택과 변경한 서비스, 자동 갱신 후의 브라우저 응답을 저장하고 4개 차트의 60개 값·막대 높이·단위와 10개 서비스 상태를 대조한다.

```sh
node experiments/verify_service_trends.cjs --synthetic
node experiments/verify_service_trends.cjs --url http://127.0.0.1:18092 --out evidence/dashboard/service-trends-live-02
```

같은 배포의 Collector에서 화면에 표시된 끝에서 두 번째 1분 구간의 원표본을 읽으려면 다음 명령을 사용한다. SQLite를 읽기 전용으로 열고 대상 Pod 스냅샷과 지정 출발지 점검 표본을 `raw-minute.json`에 보관한다. 보관한 자료는 클러스터 연결 없이 아래 마지막 명령으로 다시 계산할 수 있다.

```sh
python3 experiments/verify_trend_samples.py evidence/dashboard/service-trends-live-02 --context "$E5_CONTEXT" --kubeconfig "$KUBECONFIG"
python3 experiments/verify_trend_samples.py evidence/dashboard/service-trends-live-02
```

## 현재 장애와 최근 복구 검증

합성 브라우저는 자체 사건으로 동일 ID의 발생과 복구, 표본 ID·판정 근거, 긴 이름의 상세 보기, 빈 결과, 필터 변경 중 순서가 뒤바뀐 응답과 503 후 자동 재시도를 확인한다. 같은 화면의 요약과 추이, 1440×900 및 360px 너비도 검사한다.

```sh
node experiments/verify_incidents.cjs --synthetic
```

배포된 Collector에서는 기본 화면의 전체 사건과 ‘서비스 중단만’ 화면, 최근 서비스 중단의 발생·복구 근거 상세 화면을 각각 캡처한다. 실측 명령은 저장된 서비스 중단 복구 이력이 있는 배포를 대상으로 한다. 새 출력 디렉터리에 PNG 3장과 각 화면의 API 응답, 좌표, 복구 목록에 든 서비스 중단 사건의 원표본 조회 결과를 보관한다.

```sh
node experiments/verify_incidents.cjs --url http://127.0.0.1:18092 --out evidence/dashboard/incidents-live-02
```

## 결제 중단·복구의 실제 화면

검산만 할 때는 저장된 세 PNG, 원시 표본과 사건 ID를 대조하는 다음 명령을 사용한다.

```sh
python3 experiments/verify_payment_incident.py evidence/dashboard/payment-incident-live-01
```

아래 명령은 전용 E5 환경의 결제 Deployment를 실제로 한 차례 중단하고 원복한다. 실행 전 복제 수와 Ready 1개를 확인한다. DOWN과 신규 사건을 같은 탭에서 캡처하면 즉시 복원하며, 캡처 타임아웃에도 복원과 rollout 점검을 수행한다. 같은 탭에서 UP과 동일 ID의 복구, 근거 표본 5건을 확인한다. 새 출력 디렉터리와 현재 Collector 포트를 지정한다.

```sh
node experiments/run_payment_incident.cjs --context e5-boutique --kubeconfig "$KUBECONFIG" --url http://127.0.0.1:13894 --out evidence/dashboard/payment-incident-live-02
```

새 실행의 기본값은 ‘서비스 중단만’이다. payment-incident-live-01은 전체 피드를 사용했으며 이 동작은 `--feed all`로 선택할 수 있다.

## E3 기본 화면 시연

저장된 정상·지연·복구 화면과 Collector 원표본, 결제 가용성 및 큐 원복을 오프라인에서 확인한다.

```sh
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-delay-overview-live-01
```

새 실험을 실행할 때는 첫 번째 터미널에서 브라우저 캡처를 시작하고 두 번째 터미널에서 같은 출력 경로를 지정해 전용 E5의 지연 주입·원복 러너를 실행한다. [두 터미널의 전체 명령과 실측 자료](../evidence/dashboard/path-delay-overview-live-01/README.md)

## E4 기본 화면 시연

저장된 세 화면, 차단된 경로의 연속 실패 3회와 복구 성공 2회, 독립 대조 경로, 결제 가용성 및 큐 원복을 오프라인에서 확인한다. E3도 같은 검증기로 다시 확인할 수 있다.

```sh
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-failure-overview-live-01
python3 -B experiments/verify_path_delay_overview.py evidence/dashboard/path-delay-overview-live-01
```

새 실행에서는 저장소 루트에 두 터미널을 열고 같은 새 출력 경로를 사용한다. 첫 번째 터미널은 기본 화면 한 탭에서 전체 사건 피드를 조회한다. 정상 상태를 저장한 뒤 경로 실패를 최대 15분 기다린다.

```sh
node experiments/capture_path_delay_overview.cjs --experiment e4 --url http://127.0.0.1:13894 --out evidence/dashboard/path-failure-overview-live-02
```

두 번째 터미널은 전용 E5 환경에서만 실험을 조작한다. `normal.png`가 준비되면 해당 checkoutservice Pod가 결제 Service의 50051 포트로 보내는 TCP를 차단하고, `blocked.png`가 저장되면 원복한다.

```sh
LIMA_HOME="$E5_STATE/vms" python3 -B experiments/run_overview_delay.py --experiment e4 \
  --limactl "$E5_STATE/lima/bin/limactl" --kubeconfig "$E5_STATE/kubeconfig" \
  --capture-dir evidence/dashboard/path-failure-overview-live-02
```

[실측 화면·사건·원표본](../evidence/dashboard/path-failure-overview-live-01/README.md)

## E5 기본 화면 시연

저장된 정상·정지·결제 영향·복구 화면을 VM 전원 이력, 사건 ID와 당시 배치, Heartbeat 및 결제 표본과 오프라인으로 대조한다.

```sh
python3 -B experiments/verify_node_stop_overview.py evidence/dashboard/node-stop-overview-live-01
```

새 실행은 두 터미널에서 같은 새 출력 디렉터리를 사용한다. 첫 번째 터미널은 결제 추이와 전체 사건 피드를 조회하는 브라우저다. `normal.png`를 저장한 후 최대 20분 동안 새 노드 사건을 기다리고, 사건이 보이면 `stopped.png`를 저장한다. 결제 DOWN이 별도로 관측되면 `payment-impact.png`도 저장한다. 해당 화면의 시각은 VM 재기동 요청 및 Running 확인과 대조한다.

```sh
node experiments/capture_node_stop_overview.cjs --url http://127.0.0.1:13894 --out evidence/dashboard/node-stop-overview-live-02
```

두 번째 터미널은 전원 담당자가 사용한다. 전용 E5의 대상 워커를 정지하고 복귀시키며 전원과 배치를 `cluster.json`에 기록한다.

```sh
python3 -B experiments/run_node_stop_overview.py --state "$E5_STATE" --capture-dir evidence/dashboard/node-stop-overview-live-02
```

[실측 화면·노드 사건·결제 사건·표시 결함](../evidence/dashboard/node-stop-overview-live-01/README.md)

## E5 기본 화면 레이아웃 재생

저장소 루트에서 Chrome과 Playwright로 실행한다. 출력은 새 경로를 지정한다. 검증기는 원래 E5 실측에서 저장한 네 장면의 API 응답을 로컬 HTML에 공급한다. 실측 당시 HTML은 같은 저장소의 Git 이력에서 읽어 정지 장면의 배지 간격을 비교한다.

```sh
node experiments/replay_e5_overview_layout.cjs --out /private/tmp/e5-overview-layout-review
```

1440×900 기본 화면에서 경고 노드와 Heartbeat 판정 근거, 결제 상태 배지와 오른쪽 글줄 간격, 서비스 10행·차트 4개와 두 사건 카드의 위치를 검사한다. [재생 화면 네 장과 측정값](../evidence/dashboard/e5-overview-layout-replay-01/README.md)

## E1 기본 대시보드 실측

E5 전용 클러스터에서 frontend가 CPU 200m 한도로 실행 중일 때 저장소 루트에서 아래 명령을 실행한다. 실행기는 로컬 포트 두 개를 열고, 기본 화면에서 frontend를 선택해 정상 장면을 저장한 뒤 정적 CSS 요청을 시작한다. WARN 장면을 저장하면 부하를 종료하고 같은 사건의 복구 화면을 기다린다. 실행 환경에는 kubectl, ApacheBench, Python 3.11 이상, Node.js, Playwright 및 Chrome이 필요하다. 새 실행에는 비어 있는 새 출력 경로를 지정한다.

```sh
python3 -B experiments/run_cpu_overview.py --kubeconfig "$KUBECONFIG" --out evidence/dashboard/cpu-overview-live-03
```

이미 저장된 세 장면과 원표본은 클러스터 연결 없이 검산할 수 있다.

```sh
python3 -B experiments/verify_cpu_overview.py evidence/dashboard/cpu-overview-live-02
```

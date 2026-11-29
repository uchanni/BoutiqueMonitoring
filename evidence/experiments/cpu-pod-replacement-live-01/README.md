# 열린 frontend CPU 사건의 Pod 교체 종료

**실환경 검산 통과.** 전용 단일 노드 kind에서 frontend의 CPU 경고가 열린 상태로 정상 롤링 재시작을 요청했다. 사건 `a47582d7-e27f-458d-b7e5-472fdab23bf8`은 최근 이력으로 이동했고, 동일 ID에 종료 시각과 `pod_replaced`가 남았다. 기본 화면은 같은 Chrome 탭에서 자동 갱신됐고 종료 장면에는 ‘Pod 교체로 종료’와 양쪽 UID가 표시됐다. [정상](screen/normal.png) · [현재 경고](screen/warn.png) · [교체 후 이력](screen/recovered.png) · [검산 결과](check.json)

| 2026-11-29 UTC | 확인한 사실 |
|---|---|
| 18:23:43.891 | 원래 frontend/server(200m)에 정적 CSS 부하 시작. 해당 Pod만 포워딩했다. |
| 18:24:42.914 | 원래 UID에서 99.099%, 99.326%, 99.515% 연속 관측으로 WARNING 개방. |
| 18:24:44.616 | 브라우저에서 열린 사건 확인. 18:24:44.838에 frontend Deployment에만 재시작 요청, 18:24:44.906에 응답 수신. |
| 18:24:58.719 | Kubernetes 조회에서 원래 UID 소멸, 새 UID Ready 확인. 부하 프로세스 종료도 확인했다. |
| 18:25:02.864 | Agent가 전체 Pod 목록을 관측. 같은 resourceVersion 1537을 Kubernetes API에서 재조회해 원래 UID 부재·새 UID의 Running 상태를 검산했다. |
| 18:25:02.916 | Collector가 해당 사건을 닫았다. 종료 근거는 inventory를 보낸 Agent의 seq 106·저장 메시지 106. 정상 CPU 복구 표본은 0건이다. |
| 18:25:03.670 | 같은 탭에서 현재 장애 0건, 최근 이력의 같은 ID·종료 사유, frontend UP을 확인했다. rollout status도 성공했다. |

이전 UID는 `d13ac7d7-816c-4673-ae20-ade8864eca8f`, 새 UID는 `d2274743-38bb-406e-85ae-6a97f6e95765`다. 새 컨테이너의 이미지·리소스 설정은 이전과 같았다. 원래 Pod가 종료되면서 전용 연결이 끊겨 ApacheBench가 105,676건 완료 후 연결 리셋(54)으로 끝났다. 새 Pod의 CPU 상태는 NORMAL이었다. 브라우저/조작 시각과 Agent/Collector 시각은 각각의 기록이며, 별도의 시계 보정은 하지 않았다. [Pod 목록·사건 전이](pod-transitions.jsonl) · [원복·롤아웃 시각](timeline.json) · [CPU 이력](cpu-history.json) · [종료 순간 PodList](inventory-at-closure.json) · [Agent 수신 응답](agent-receipt.json) · [현재·종료 목록](final-incidents.json)

**첫 시도와 회귀 검증.** 첫 시도는 경고가 열린 뒤 포워드가 끊겨 재시작을 요청하지 않았다. 동일 UID에서 낮은 CPU 표본 296·326을 받고 같은 사건이 일반 복구 `cpu_recovered`로 닫혔다. 다음 시도에서는 독립 Collector 포워드를 사용했고 CPU 임계값·부하 상한·kubelet 설정은 그대로 유지했다. 합성 테스트 10개와 이전 E1 기본 화면의 정상 복구 검산도 통과했다. 이 단일 노드 실측은 다른 노드로 재배치되는 경우를 포함하지 않는다. [첫 시도](attempt-01/README.md) · [합성·마이그레이션 테스트](synthetic-tests.txt) · [이전 E1 검산](e1-regression.json) · [배포 이미지와 해시](deployment.json)

## 재현과 새 E5 이미지 시험

저장 자료만 재검산할 때는 다음 명령을 실행한다.

```sh
python3 -B experiments/verify_cpu_replacement.py evidence/experiments/cpu-pod-replacement-live-01
python3 -B experiments/verify_cpu_overview.py evidence/dashboard/cpu-overview-live-02
python3 -B -m unittest -v src.collector.test_cpu_replacement src.collector.test_cpu
```

전용 kind에서 재현할 때는 새 OUT을 지정한다. `KUBECONFIG`는 해당 클러스터의 파일이고 `COLLECTOR_PORT`는 살아 있는 Collector 루프백 포워드다. 실행기는 기존 frontend Pod에 별도의 동적 로컬 포트를 열고 종료 시 정리한다. 동시에 8개, 최대 95초·200,000건으로 제한한다. 원래 Pod가 사라지면 해당 연결도 끝난다. 성공한 증거와 실패 시도는 각각 별도 디렉터리에 유지한다.

```sh
python3 -B experiments/run_cpu_replacement.py --kubeconfig "$KUBECONFIG" \
  --context kind-boutique-cpu-lifecycle --collector-port "$COLLECTOR_PORT" --out "$OUT"
python3 -B experiments/verify_cpu_replacement.py "$OUT"
```

새 E5 이미지 시험은 [E5 이미지 빌드·반입·배포 안내](../../../deploy/e5/README.md)를 따른다. 각 노드에 cpu-lifecycle-v1 Agent 이미지가 반입됐는지, Collector와 node-agent가 같은 버전으로 Ready인지, frontend가 단일 200m replica인지 확인한다. 위 명령의 context를 `e5-boutique`로 바꾸고 E5 전용 kubeconfig와 포워드를 사용한다. 종료 증거의 observer_node_id에 맞는 Agent 로그 및 전체 네임스페이스 PodList를 검산한다. [사전 기준](criteria.md) · [관측 증거 계약](../../../docs/cpu-inventory.md)

# 체크아웃 결제·배송 경로와 독립 결제 대조 probe

5초 UTC 구간마다 체크아웃 Pod에서 결제와 배송으로 새 TCP 연결을 동시에 시도한다. 독립 payment-probe는 같은 주기에 결제를 점검한다. 연결을 닫은 뒤 `monitoring/collector:8000`의 `POST /api/v1/path-samples`에 측정 결과를 보낸다.

| 출발지 ID | Pod와 컨테이너 | 목적지 |
|---|---|---|
| `checkoutservice` | `boutique/checkoutservice` Deployment의 `path-probe`. 실제 주문을 보내는 `server`와 Pod 네트워크 공간을 공유한다. | `paymentservice.boutique.svc:50051`, `shippingservice.boutique.svc:50051` |
| `payment-probe` | `monitoring/payment-probe` Deployment의 `path-probe`. 기존 E2 가용성 Agent와 같은 Pod에서 대조 경로를 측정한다. | `paymentservice.boutique.svc:50051` |

`source_id`는 Pod의 `app` 라벨, `source_pod_uid`는 Downward API의 `metadata.uid`다. 두 필드로 출발지와 실제 Pod를 함께 확인할 수 있다. `agent_id`는 출발지 ID와 Pod UID를 조합하며 `boot_id`는 프로세스 기동마다 새로 만든다. 체크아웃은 같은 구간의 결제·배송에 각각 다른 seq와 같은 관측 시작 시각을 부여한다. 재전송 시 본문과 `(agent_id, boot_id, seq)`를 유지한다.

`observed_at`은 시도 시작 UTC다. DNS 조회와 TCP 연결에는 총 1초의 제한을 두며, `latency_ms`는 DNS 조회가 끝난 뒤 새 TCP 연결에 걸린 시간이다. 성공 시 측정한 밀리초를 그대로 전송한다. TCP 연결 오류는 `error`, 연결 제한시간 초과는 `timeout`, 목적지 주소를 구하지 못한 경우는 `unknown`이고 모두 지연값은 null이다. 주기 하나가 지나가면 누락된 주기를 건너뛴다. 이 probe가 측정하는 TCP 연결 시간과 실제 주문의 처리 시간은 별도로 기록한다.

## 빌드와 적용

기존 Online Boutique v0.10.7, 결제 가용성 Agent와 경로 API를 지원하는 Collector가 있는 전용 kind 클러스터를 사용한다. [로컬 배포 가이드](../README.md)로 클러스터를 생성한 셸에서 프로젝트 루트를 작업 디렉터리로 사용한다. 그 셸에 설정된 `cluster`, `ctx`, `KUBECONFIG`가 실험 대상이다. `kind`는 사용 중인 kind 실행 파일의 경로로 대체할 수 있다.

```sh
python3 -B -m unittest discover -s src/agent -v
docker build -t boutique-path-agent:l2-multi-v1 -f src/agent/Dockerfile.path src/agent
kind load docker-image boutique-path-agent:l2-multi-v1 --name "$cluster"

kubectl --context "$ctx" -n monitoring patch deployment/payment-probe --type=strategic --patch-file deploy/paths/sidecar.patch.yaml
kubectl --context "$ctx" -n boutique patch deployment/checkoutservice --type=strategic --patch-file deploy/paths/sidecar.patch.yaml
kubectl --context "$ctx" -n monitoring rollout status deployment/payment-probe
kubectl --context "$ctx" -n boutique rollout status deployment/checkoutservice
```

같은 strategic merge patch를 두 Deployment에 한 번씩 적용한다. 기존 컨테이너의 이름·이미지·환경 설정을 유지하고 `path-probe`만 추가한다. 패치는 재적용할 수 있다. probe는 비루트로 실행하고 Linux capability를 모두 내리며, 서비스 계정 토큰 경로에는 읽기 전용 빈 볼륨을 사용한다. 기존 Pod 교체가 끝난 뒤 정상 대조 구간을 시작한다.

## 배포 결과 확인

```sh
kubectl --context "$ctx" -n boutique get pods -l app=checkoutservice -o 'custom-columns=POD:.metadata.name,UID:.metadata.uid,IMAGES:.spec.containers[*].image'
kubectl --context "$ctx" -n monitoring get pods -l app=payment-probe -o 'custom-columns=POD:.metadata.name,UID:.metadata.uid,IMAGES:.spec.containers[*].image'
kubectl --context "$ctx" -n boutique logs deployment/checkoutservice -c path-probe --tail=3
kubectl --context "$ctx" -n monitoring logs deployment/payment-probe -c path-probe --tail=3
kubectl --context "$ctx" -n monitoring logs deployment/payment-probe -c agent --tail=1
kubectl --context "$ctx" -n monitoring port-forward --address 127.0.0.1 svc/collector 18095:8000
```

포트포워드가 열린 동안 다른 셸에서 조회한다.

```sh
curl -fsS 'http://127.0.0.1:18095/api/v1/path-state'
curl -fsS 'http://127.0.0.1:18095/api/v1/path-history?source_id=checkoutservice'
curl -fsS 'http://127.0.0.1:18095/api/v1/path-history?source_id=payment-probe'
```

각 출발지 로그에서 `delivered:true`를 확인하고 history의 Pod UID와 실제 Pod UID를 대조한다. 기존 E2 가용성은 `GET /api/v1/payment-state`로 확인한다. E3의 실험 기준은 대상 경로에서 250ms 초과 성공 3회 연속으로 WARNING 사건이 열리고, 250ms 이하 성공 2회 연속으로 같은 사건이 닫히는 것이다. 대조 경로의 성공 표본과 실제 주문도 같은 실행 구간에 기록한다.

E4는 체크아웃과 독립 대조 출발지의 결제 표본을 사용한다. 체크아웃 경로에서 3회 연속 오류 또는 시간 초과가 발생하면 Collector에 CRITICAL 사건이 열린다. 같은 화면에서 대조 경로의 연결 성공과 결제 서비스의 UP 상태를 확인할 수 있다. [경로 데이터와 판정 계약](../../docs/path-api.md)

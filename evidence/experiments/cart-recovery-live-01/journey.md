# 결제 전 장바구니 HTTP 500 보완 검증

**결과** · 2026-11-29 14:00:44.700~14:12:44.898 UTC, 720.198초 동안 25개의 서로 다른 세션에서 주문 25건이 완료됐다. 30초 간격으로 샘플링했고 연속 주문 시작 간격의 최댓값은 30.067초였다. 25건 모두 상품 상세와 장바구니의 Sunglasses·SKU OLJCESPC7Z가 일치하고 수량은 1이었다. 홈, 상품, 장바구니, 주문 완료 응답 총 100개에서 HTTP 500은 0건이었고 서로 다른 확인번호 25개를 받았다. 각 시점에서 동일 UID·컨테이너가 Ready였고 재시작은 0회였다. 독립적인 HTML 발췌용 주문 1건은 이 분모에서 제외했다. [오프라인 검산 결과](journey-check.json)

## 보완 전

E5의 상품 상세 URL `/product/OLJCESPC7Z`가 HTTP 500을 반환했고 본문에는 frontend에서 cartservice:7070으로 연결할 때 거부됐다는 오류가 있었다. 당시 e5-server의 cartservice 서버 컨테이너는 메모리 요청 64Mi, 한도 128Mi였다. 동일 Pod에서 서버 재시작 수는 24회였고, 마지막 컨테이너는 13:48:01~13:55:15 UTC에 실행되다가 OOMKilled(137)로 종료됐다. 함께 배포된 관측기 재시작은 0회였다. [실제 상품 응답](initial-http.txt) · [이전 Pod](initial-pod.json)

## 보완 후 검증 방법

수정된 cartservice 서버는 메모리 요청 128Mi, 한도 256Mi로 14:00:03 UTC에 시작했다. 이전 Pod는 e5-server, 새 Pod는 e5-worker-a에 배치됐다. 독립 검증기는 Kubernetes에서 이전 Pod가 사라지고 다른 UID의 단일 Pod가 Ready가 된 시점부터 여정을 실행했다. 전후에 메모리 설정과 노드 배치가 모두 달라졌으므로 이 관측만으로 둘의 영향을 분리할 수 없다.

한 여정은 새 쿠키 세션에서 홈 → 상품 상세 → 장바구니에 1개 추가 → 결제로 이어진다. 응답의 상품명·SKU, 실제 장바구니 행의 링크·이름·SKU·수량, 완료 문구 및 확인번호를 검사했다. 각 단계에서 얻은 세션 쿠키는 해시만 기록했다. 요청별 HTTP 상태는 리디렉션을 따라간 후의 최종 응답이고, 원문 해시와 최종 경로도 저장했다. 대표 주문은 별도로 한 건 수행해 실제 상품 본문·장바구니 HTML 행·확인번호 발췌를 남겼다. [반복 실측](orders.jsonl) · [별도 주문 원문 발췌](one-order.json)

## 재현

전용 E5의 kubeconfig와 frontend 루프백 포트포워딩을 준비한다. 기존 기록을 보존하도록 새 출력 디렉터리를 사용한다. 보완 전에 원본을 기록한다.

```sh
mkdir -p "$OUT"
kubectl --kubeconfig "$KCFG" --context e5-boutique -n boutique get pods -l app=cartservice -o json > "$OUT/initial-pod.json"
curl -s -w '\nHTTP %{http_code}\n' "http://127.0.0.1:$PORT/product/OLJCESPC7Z" | rg 'rpc error|HTTP [0-9]{3}' > "$OUT/initial-http.txt"
```

담당자가 수정 Pod를 배포하면 다음을 실행한다. 원래 문제가 나타난 자료의 오프라인 검산은 마지막 명령만 실행하면 된다. 운영 중 재현할 때 초기 HTTP 상태는 관측 시점에 따라 달라지며 성공·실패를 그대로 기록한다.

```sh
python3 -B experiments/observe_cart_recovery.py --kubeconfig "$KCFG" --port "$PORT" --out "$OUT"
python3 -B experiments/observe_cart_recovery.py --kubeconfig "$KCFG" --port "$PORT" --out "$OUT" --example
python3 -B experiments/verify_cart_recovery.py "$OUT"
```

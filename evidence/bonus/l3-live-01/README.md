# L3 · 실제 TCP 호출자의 발견과 만료

2026-11-29 전용 E5 클러스터에서 실행했다. 매번 무작위 이름을 생성하는 실험기가 `boutique` 네임스페이스에 Pod와 Service를 만들고, frontend의 정적 CSS에 읽기 전용 GET을 보냈다. 전용 Service는 같은 이름의 Pod를 선택한다. Chrome은 1440×900에서 토폴로지 탭 한 개를 유지했다. [배포 이미지와 소스 해시](deployment.json)

- **호출 전**(조회 기준 13:24:50.218 UTC)에는 호출자 Pod가 Running이었고 Service도 존재했다. 그래프에는 기존 노드 10개만 있었다. [화면](before.png) · [같은 시각의 그래프·소켓과 리소스 식별자](before.json)
- **호출 중**(13:24:55.190 UTC)에는 `l3-reader-bdb47e70 → frontend` 간선과 새 호출자 노드가 함께 표시됐다. 호출자 IP·포트는 `10.42.1.20:35510`, Pod UID는 `d3fed868-d21d-44d8-9997-9070f5069025`였다. frontend 수신 관측기의 도착지는 `10.42.1.19:8080`, Pod UID는 `21bf83e9-eddc-4c52-bb83-a8abaec36553`였다. 첫 표본의 수신 95B·송신 3030B가 양방향 데이터를 뒷받침한다. [화면](active.png) · [같은 시각의 그래프·소켓](active.json)
- **실제 응답**은 13:24:51.377~13:25:15.445 UTC에 같은 연결에서 GET 25회, 모두 HTTP 200 및 각 2763바이트였다. 클라이언트가 접속한 곳은 frontend Service의 `10.43.138.223:80`이다. [요청별 응답과 소켓 주소](http.json)

- **만료** 시각은 Collector 기준 13:30:15.993619 UTC였다. 마지막 양방향 표본은 13:25:15.993619 UTC였다. 그로부터 299.999999초가 지난 조회에는 호출자 노드·간선·마지막 원표본이 모두 남았고, 정확히 300초가 지난 조회에서는 셋 모두 사라졌다. 같은 탭의 다음 화면(13:30:20.189650 UTC)은 기존 노드 10개를 표시했다. 그때도 호출자 Pod는 같은 UID로 Running이었고 Service UID도 동일했다. [만료 화면](expired.png) · [만료 시점 API와 배치](expired.json) · [경계 양쪽의 응답](boundary.json)

검산기는 세 PNG의 해시와 크기, API와 화면의 노드·간선, 관측·수신 시각, 소켓 주소 및 양쪽 Pod UID를 대조했다. 실험 종료 후 호출자 이름으로 Pod와 Service를 다시 조회한 결과는 0건이었다. [실행 기록](run.json) · [독립 검산 결과](independent-check.json) · [정리 조회](cleanup.json)

기본 화면의 가용성 분모는 10개다. 호출 전·중에는 9 UP, cartservice 1 UNKNOWN이었고 만료 화면에서는 9 UP, cartservice 1 DOWN이었다. cartservice의 상태 변화 원인은 이 실험에서 조사하지 않았다. 이 실험이 측정한 수치는 수신 측 소켓의 송수신 누적 바이트와 그 소켓을 관측한 횟수다. HTTP 요청 횟수는 별도로 호출자에서 기록했다.

## 재현 및 검산

L3 Collector와 frontend 수신 관측기를 배포한 E5 클러스터에서 Collector를 로컬 포트에 연결한다. 실험기는 e5-worker-a에 이미 배포된 Python 기반 독립 probe 이미지로 새 호출자를 실행한다. Node.js, Playwright, Chrome, kubectl, Python 3.11 이상을 사용한다. 실측 파일을 보존하도록 새 출력 경로를 지정한다.

```sh
node experiments/capture_discovery.cjs --url http://127.0.0.1:13894 \
  --kubeconfig "$KUBECONFIG" --out evidence/bonus/l3-live-02
python3 -B experiments/verify_discovery.py evidence/bonus/l3-live-02
```

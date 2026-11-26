# E5 워커 VM 정지와 결제 가용성

2026-11-26 전용 E5 클러스터에서 통합 담당이 결제 Pod가 있는 `e5-worker-b` VM 한 대를 정지하고 복귀시켰다. Collector는 `e5-server`, 결제 독립 probe는 `e5-worker-a`에 있었다. 브라우저는 기본 화면의 결제 추이와 전체 사건 피드를 유지했고 1440×900의 같은 탭에서 네 장면을 기록했다. [전원·Kubernetes 배치·VM 식별자](cluster.json)

| 실제 화면 | 캡처 UTC | 워커 Heartbeat | 결제 상태 | Ready / 독립 TCP |
|---|---|---|---|---|
| [정상](normal.png) | 06:07:52.421 | HEALTHY | UP | 1 / success |
| [VM 정지 확인 후](stopped.png) | 06:08:12.080 | SUSPECTED | UNKNOWN | 1 / timeout |
| [VM 재기동 중 결제 영향](payment-impact.png) | 06:08:57.403 | SUSPECTED | DOWN | 0 / error |
| [복구](recovered.png) | 06:09:27.094 | HEALTHY | UP | 1 / success |

**노드 사건.** 마지막 유효 Heartbeat는 06:07:50.448128 UTC(표본 32207)에 수신됐다. 20.262초 뒤인 06:08:10.710067에 WARNING 사건 `31c26c11-9e74-4f55-8463-672776ef8d31`이 열렸다. 당시 고정된 배치에는 paymentservice Pod `paymentservice-67587b995d-pz6cj`(UID `b4c13309-810f-4366-a514-a3853d6aeecb`)가 있었다. 정지 구간에도 서버와 다른 워커의 유효 Heartbeat는 수신됐다. 복귀한 워커의 새 Agent 기동에서 순번 1·2(표본 32243·32246)를 받아 06:09:23.562393에 같은 사건이 복구됐다. 복귀 전후 VM machine ID·Kubernetes Node UID, 결제 Pod UID와 배치가 일치했다. [노드 발생 상세](stopped-detail.png) · [동일 사건 복구 상세](recovered-detail.png)

**결제 사건.** 노드 경고 당시 Ready 1개와 TCP timeout이 함께 관측돼 가용성은 UNKNOWN이었다. 이후 지정 probe의 연속 세 표본(94072·94080·94093)이 Ready 0개·error여서 06:08:55.070728 UTC에 별도의 CRITICAL 사건 `45208b3c-5557-43a3-aa6f-86e1efcc127b`이 열렸다. VM 정지 확인은 06:07:58.475, 재기동 요청은 06:08:56.949, Running 확인은 06:09:08.025였다. 결제 사건은 재기동 요청 전에 열렸고, DOWN 화면은 **요청 0.454초 후, Running 확인 전**에 캡처됐다. 결제는 Ready 1개·success 2회(94142·94152)로 06:09:25.019194에 복구됐다. 최종 화면은 서비스 10개 UP, 두 결제 TCP 경로 NORMAL, 열린 사건 0건이었다. [화면·API·원표본 대조값](capture.json) · [Collector SQLite 독립 대조](collector-check.json)

**화면 가독성.** 정지 직후 대표 카드는 결제로 가는 TCP 경로 사건이었다. 노드 ID, 당시 결제 배치와 20초 판정 근거는 같은 탭의 ‘전체 보기’에서 확인했다. 1440×900에서 결제 행의 `UNKNOWN · 관측 불가` 배지와 오른쪽 판정 근거 첫 글자가 겹친다. 당시 상태와 Ready·TCP 값은 서비스 요약, 원표본 상세 및 결제 상태 API에서 대조했다. [정지 직후 원본 화면](stopped.png)

캡처 시각과 VM 조작 시각은 호스트 기준, 사건 판정·표본 수신 시각은 Collector 기준 UTC다. 저장 파일 검산과 새 실행의 두 터미널 명령은 [E5 기본 화면 시연 안내](../../../experiments/README.md#e5-기본-화면-시연)에 있다.

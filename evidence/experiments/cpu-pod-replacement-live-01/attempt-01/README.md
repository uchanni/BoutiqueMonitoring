# 첫 시도 · 일반 CPU 복구

원래 frontend에 부하를 시작한 뒤 18:22:52.879 UTC에 사건 `d5f89718-0cb3-482e-afe8-df41f566b05a`가 열렸다. 18:22:57에 화면용 Collector 포트포워드가 끊겼고 제한 시간 안에 WARN 캡처를 확보하지 못해 frontend 재시작을 요청하지 않았다. 18:23:01.963에 부하가 종료됐다. 동일 UID의 낮은 CPU 표본 두 개([296, 326])로 18:23:22.897에 같은 사건이 `cpu_recovered`로 닫혔다. 이는 일반 CPU 복구 대조로 보존한다. [포워드 오류](port-forward-error.txt) · [상태·사건](cpu-state.json) · [CPU 표본](cpu-history.json) · [타임라인](timeline.json)

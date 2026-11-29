# frontend CPU 경고 중 Pod 교체 수용 기준

전용 kind-boutique-cpu-lifecycle 클러스터, boutique/frontend 한 개 replica·서버 한도 200m. 먼저 HTTP 200 CSS와 현재 CPU 정상·열린 대상 사건 0건을 확인한다. 기존 E1의 ApacheBench 설정을 사용하며 원래 Pod에만 동시 연결 8개, 최대 95초·200,000건을 허용한다. 일반 rolling restart에서 기존 Pod의 포트포워드가 끊기면 해당 부하도 끝난다. Collector 포워드는 별도로 유지한다.

1. 같은 UID의 서로 다른 유효 CPU 관측 3개가 연속 80% 이상이고 새 WARNING 사건이 열린 것을 확인한다. 기본 화면에서 정상·경고를 촬영한다.
2. 해당 ID가 열린 상태에서 frontend Deployment에 rolling restart를 한 번 요청한다. Pod 목록에 두 UID가 공존하는 기간과 이전 UID 소멸·새 UID Ready를 기록한다. Ready 확인 후 부하 프로세스를 종료한다.
3. 같은 ID가 현재 목록에서 빠지고 최근 이력에 한 건 남아야 한다. 종료 유형 pod_replaced, 종료 시각, 이전·새 UID 및 근거를 원자료로 검증하고 화면에서 Pod 교체 종료 문구를 확인한다. 정상 CPU 하강 판정으로 먼저 닫힌 경우는 별도 시도로 기록한다.
4. 기존 저부하 2회 복구 자료와 합성 교체 반례도 재확인한다. 실제 부하 및 특이 시각은 호스트와 Collector 시계를 구분한다. 정상 롤아웃·새 UID의 정상 상태와 부하 종료를 확인한다.

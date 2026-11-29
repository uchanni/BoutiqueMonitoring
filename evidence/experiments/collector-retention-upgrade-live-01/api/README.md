# E5 Collector 배포 전후 API 대조

기존 E5에서 service-retention-v1 배포 전(2026-11-29 18:45:29.621 UTC)과 배포 후(18:46:49.834 UTC)에 가용성 사건 피드와 각 원표본 상세 경로를 GET으로 조회했다. 두 번 모두 피드가 반환한 최근 복구 10건은 cartservice 사건이었다. **같은 사건 10/10건의 전체 필드와 상세 표본 50/50개의 전체 12개 필드가 일치했다.** [배포 전](before.json) · [배포 후](after.json) · [비교 결과](check.json)

기준 사건은 `7235e9d4-d788-46dd-927a-b5f84455c091`이다. 원표본 366822·366835·366841에서 5초 주기 연속 Ready 0·TCP 실패를, 367207·367218에서 연속 Ready 양수·TCP 성공을 검산했다. 각 단계 마지막 표본의 수신 시각과 사건의 발생·복구 시각이 일치했다. 최근 목록에 표시된 10건이 이번 실환경 대조의 분모다. 7일 보존 경계는 [별도 합성 시계 검증](../../service-retention-synthetic-01/README.md)에서 다룬다.

저장소 루트에서 다음 명령으로 두 파일을 다시 대조한다. 클러스터 접속은 필요하지 않다.

```sh
python3 -B experiments/verify_retention_upgrade.py check evidence/experiments/collector-retention-upgrade-live-01/api
```

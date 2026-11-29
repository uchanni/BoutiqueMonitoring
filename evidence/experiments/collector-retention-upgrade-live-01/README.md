# E5 기존 Collector 이미지 교체와 사건 보존

2026년 11월 30일 03:46 KST, 기존 3노드 `e5-boutique`의 `monitoring/collector`를 `multiroute-v1`에서 `service-retention-v1`로 교체했다. 실행 중인 Deployment의 이미지 필드만 변경했다. Recreate 방식으로 새 Pod가 e5-server에서 Ready가 됐다. Deployment UID와 PVC `payment-collector-data`, 연결된 PV의 UID가 전후 동일했다. [교체 전](deployment-before.json) · [교체 후](deployment-after.json) · [세 노드의 이미지 ID](images.json)

| 검증 대상 | 배포 결과 |
|---|---|
| 가용성 데이터 전체 | 배포 전 SQLite 온라인 백업의 가용성 사건 29건(결제 외 26건·결제 3건), 표본 379,576건(결제 외 340,278건·결제 39,298건)을 배포 후 온라인 사본과 대조했다. 기존 기본키 누락 0건, 열 값 변경 0건이었다. 배포 후 사본에는 새 표본 220건도 있었다. [테이블별 비교](sqlite-comparison.json) |
| 공개 API | 가용성 최근 복구 10건의 사건과 각 사건의 발생·복구 5개 원표본, 총 50건의 모든 필드가 일치했다. [시점별 HTTP 응답과 검산 명령](api/README.md) |
| 기본 대시보드 | Chrome에서 배포 전후 각각 전체 현황과 최근 복구 상세를 열었다. 배포 후 서비스는 10개 모두 UP, 상품 상세 점검은 성공이었다. 기준 사건의 ID, 발생·복구 시각, Ready·TCP 결과와 표본 ID가 일치했고 같은 페이지에서 새 조회 시각으로 자동 갱신됐다. [배포 전 전체 화면](dashboard/before/overview.png) · [배포 후 전체 화면](dashboard/after/overview.png) · [배포 전 사건 상세](dashboard/before/detail.png) · [배포 후 사건 상세](dashboard/after/detail.png) |

기준 사건 `7235e9d4-d788-46dd-927a-b5f84455c091`은 기존에 복구된 cartservice 장애다. 발생 근거는 Ready 0·TCP 오류 3회(366822, 366835, 366841), 복구 근거는 Ready 1·TCP 성공 2회(367207, 367218)다. 7일 경계의 동작은 [합성 시계 실험](../service-retention-synthetic-01/README.md)에서 검증했고, 이번 실험에서는 기존 클러스터에 남은 실제 사건을 조회했다.

배포 전 온라인 백업은 e5-server의 소유자 전용 임시 디렉터리에 보관했다. `PRAGMA quick_check` 결과는 `ok`였다. 배포 후에는 운영 DB의 별도 온라인 사본을 사용해 두 사본을 기본키로 조인하고 모든 열을 비교했다. 종료 후 비교용 사본은 정리했다. 배포 이미지에서 실행 중인 `services.py`와 `overview.html`의 SHA-256은 커밋 `8c55dc5`의 파일과 일치했다. [백업 식별자·위치·무결성](backup.json)

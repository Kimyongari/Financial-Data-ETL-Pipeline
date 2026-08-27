# 파이프라인 구조 (Airflow)

DAG 8개가 어떻게 이어져 있고, 속도 제한과 실패 복구가 어떻게 동작하는지 정리.

## DAG 목록과 연결

```
dart_corp_list ──▶ dart_company ──▶ dart_report_meta ──▶ dart_report_origin
(매일 07:00 시계)                                     └─▶ dart_fin_stmt ──▶ derived_calc_metrics

market_daily_stock (매일 08:00 시계, 평일)

derived_llm_da (수동 트리거 전용 — LLM 비용 때문에 자동 연쇄에서 제외)
```

| DAG | 하는 일 | 트리거 |
|---|---|---|
| dart_corp_list | corpCode.xml 전문을 받아 corp_list와 diff 동기화 | 매일 07:00 |
| dart_company | 상장사 개황 수집 → company | corp_list 성공 시 |
| dart_report_meta | 정기보고서 공시 목록 수집 → report_meta | company 성공 시 |
| dart_report_origin | 원문 XML 수집 → report_origin | report_meta 성공 시 |
| dart_fin_stmt | 재무 전계정 수집 → fin_stmt + report_meta 역채움 | report_meta 성공 시 |
| derived_calc_metrics | fin_stmt에서 파생지표 SQL 계산 (API 콜 0) | fin_stmt 성공 시 |
| derived_llm_da | 원문에서 감가상각 LLM 추출 → calc_metrics 보완 | 수동 |
| market_daily_stock | KRX 3시장 일별 시세 수집 → daily_stock | 매일 08:00 (평일) |

## Asset — DAG를 잇는 방법

DAG 사이 순서는 `dags/pipeline_assets.py`의 Asset 상수로만 잇는다.
Asset은 데이터가 아니라 문자열 이름표다. 생산자 DAG의 마지막 태스크가 성공하면
이름표에 이벤트가 찍히고, 그 이름표를 `schedule`로 구독하는 DAG가 출발한다.

```python
# 생산자 쪽                              # 소비자 쪽
@task(outlets=[FIN_STMT_ASSET])          @dag(schedule=[FIN_STMT_ASSET], ...)
def summarize(...): ...
```

양쪽 모두 반드시 pipeline_assets의 상수를 import해서 쓴다 — 문자열을 직접
쓰면 오타 하나로 연결이 끊기는데 에러도 안 난다.

## 자가치유 — 왜 며칠 죽어도 괜찮은가

모든 수집 DAG는 "전체를 다시"가 아니라 **밀린 것만** 집어간다.

- 공시·재무·원문: report_meta의 상태 컬럼(`doc_status`/`fin_status`)이
  pending인 것만 대상. 성공하면 done, 원문이 없는 공시는 not_available
  (정상 응답이므로 재시도 안 함), 오류는 failed(재시도 대상)로 남는다.
- 시세: 시작일이 항상 `마지막 적재일 + 1`. 테이블이 비어 있으면 2020-01-02부터라
  첫 실행이 곧 전량 백필이다.
- 감가상각 LLM: llm_da의 `parse_status='pending'`만 파싱한다.

그래서 어디서 끊겨도 다음 실행이 이어받고, 태스크는 전부 멱등이다
(UPSERT — 같은 배치를 몇 번 돌려도 행이 늘지 않는다).

## 속도 제한 — OpenDART 분당 한도

OpenDART는 분당 1,000콜을 넘기면 IP가 차단된다. DAG마다 따로 제한하면 동시에
돌 때 합산이 넘으므로, 전 DAG 공용 **pool**로 묶었다.

```
Airflow pool "opendart_api" (슬롯 6, airflow-init이 생성)
  × 요청 간 간격 0.5초 (Variable dart_request_interval_sec)
  = 최대 6 × 2콜/초 = 720콜/분
```

API를 부르는 태스크는 전부 `@task(pool="opendart_api")`라, 어떤 DAG 조합이
동시에 돌아도 합산 호출량이 한도 안에 있다.

## 동시성 설정 — 상위부터 하위까지

| 층 | 설정 | 값 | 위치 |
|---|---|---|---|
| Airflow 전체 | parallelism | 32 | docker-compose.yml |
| API 호출 총량 | pool opendart_api | 6 | airflow-init |
| DAG 하나 | max_active_runs | 1 (전 DAG) | 각 DAG 파일 |
| 태스크 하나 | max_active_tis_per_dag | DAG별 상이 | 각 DAG 파일 |
| 호출 사이 | dart_request_interval_sec | 0.5초 | Variable |

max_active_runs=1은 필수다 — 같은 행을 두 Run이 동시에 UPSERT하면 서로 덮어쓴다.

## 태스크 공통 패턴

수집 DAG는 모두 같은 뼈대다.

```
list_batches            대상(pending)을 골라 배치로 자름 — API 콜 없음
      │  (동적 태스크 매핑: 배치마다 태스크 인스턴스 생성)
      ▼
load_chunk × N          배치 하나 = API 호출 + 정규화 + UPSERT + 상태 기록
      ▼
summarize               이번 실행 요약 + 테이블 누계 로그 + Asset 발행
```

배치로 쪼개는 이유: 실패 시 그 배치만 재시도되고, UI에서 진행이 보이고,
pool 슬롯 단위로 병렬이 된다. 재시도는 `retries=2` + `execution_timeout`이
기본이라 네트워크 단절과 매달린 태스크 양쪽을 커버한다.

derived_calc_metrics만 예외로 **직렬 체인**이다 — 태스크 전부가 같은 테이블을
UPDATE해서 병렬로 돌리면 행 잠금 교착(deadlock)이 난다 (실측).

## Airflow 3에서 2.x와 다른 점

2.x 문서를 그대로 따르면 걸리는 지점만.

| 항목 | 2.x | 3.x (이 프로젝트) |
|---|---|---|
| 웹 서버 | `airflow webserver` | `airflow api-server` |
| DAG 파싱 | 스케줄러 겸임 | `dag-processor` 분리 |
| DAG import | `airflow.decorators` | `airflow.sdk` |
| `dags/`의 sys.path | 자동 추가 | 자동 추가 안 됨 → compose에 `PYTHONPATH` 지정 |
| catchup 기본값 | True | False |

공용 패키지(`dart/`·`db/`·`derived/`·`market/`)는 `/opt/airflow/packages`에
마운트되고 `PYTHONPATH`로 잡혀 있다. 새 패키지를 추가하면 compose에 마운트를
넣고 재생성해야 한다 — 마운트 전에 공용 모듈에서 import부터 하면 기존 DAG가
전부 ImportError로 깨진다.

## 자주 쓰는 명령

```bash
cd ~/Documents/DARTS

# DAG 인식·문법 오류
docker compose exec airflow-scheduler airflow dags list
docker compose exec airflow-scheduler airflow dags list-import-errors

# 켜기 / 끄기 / 수동 트리거
docker compose exec airflow-scheduler airflow dags unpause dart_corp_list
docker compose exec airflow-scheduler airflow dags trigger dart_fin_stmt --conf '{"limit": 2}'

# 실행 이력과 태스크 상태
docker compose exec airflow-scheduler airflow dags list-runs dart_fin_stmt
docker compose exec airflow-scheduler airflow tasks states-for-dag-run <dag_id> <run_id>
```

운영 주의 두 가지.

- 코드는 라이브 마운트라 저장 즉시 반영된다. **큰 배치가 도는 중에는 공용
  모듈을 고치지 말 것** — 저장 순간 시작된 태스크가 반쪽 파일을 import하다 죽는다.
- DAG 파일이 DAG를 0개 등록하게 되면 메타DB의 옛 import_error 레코드가 저절로
  안 지워진다. DAG가 다시 등록되면 사라진다.

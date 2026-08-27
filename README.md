# DARTS

DART 정기보고서(사업·반기·분기)와 국내 주식 시세를 매일 수집해 PostgreSQL에 쌓고,
재무제표에서 CAPEX·순차입금·감가상각·EBITDA 같은 파생지표를 계산하는 파이프라인.

Airflow 3.1.3 (LocalExecutor) + PostgreSQL 17.10, 전부 docker compose로 뜬다.

## 구조

```
OpenDART ──▶ dart_corp_list ─▶ dart_company ─▶ dart_report_meta ─▶ dart_report_origin  (공시 원문)
 (매일 07:00)                                                  └─▶ dart_fin_stmt ─▶ derived_calc_metrics
                                                                    (재무 전계정)      (파생지표 계산)
KRX ─────▶ market_daily_stock                                       derived_llm_da
 (매일 08:00, 전일 시세)                                             (LLM 감가상각 보완 — 수동 트리거)
```

DAG는 테이블당 하나씩이고, 화살표는 Airflow Asset으로 이어져 있다 —
앞 DAG가 성공하면 뒤 DAG가 자동으로 출발한다. 하루 한 번 뿌리(corp_list)만
시계로 돌면 나머지가 연쇄되고, 밀린 것(pending)만 집어가므로 며칠 죽어 있어도
다음 실행이 알아서 따라잡는다.

코드 배치는 세 층이다. 의존 방향은 한쪽뿐이라 순수 파이썬 층은 Airflow 없이도 돈다.

```
dags/                 Airflow 지시서 — 순서·스케줄·재시도만
dart/  market/        API 클라이언트 (OpenDART / KRX) — 어디에도 의존하지 않음
db/  derived/         SQL·적재·파생 계산 — dart/market을 쓸 수 있음
```

## 테이블

| 스키마.테이블 | 내용 | 규모 |
|---|---|---|
| dart.corp_list | DART 전체 법인 목록 | 12만 법인 |
| dart.company | 상장사 개황 (업종·결산월·종목코드) | 3.9천 사 |
| dart.report_meta | 정기보고서 공시 목록 + 수집 상태 | 8만 건 |
| dart.report_origin | 공시 원문 XML 전체 | 8만 건 · 19GB |
| dart.fin_stmt | 재무제표 전계정 (세로형) | 1,680만 행 |
| market.daily_stock | 일별 시세 (종가·상장주식수·시가총액) | 440만 행 · 2020~ |
| derived.calc_metrics | 파생지표 — 매출·영업이익·CAPEX·순차입금·감가상각·EBITDA | 11만 행 |
| derived.llm_da | 감가상각 LLM 추출 원천 + 검증 기록 | 1.4만 건 |

컬럼 단위 정의는 [docs/schemas.md](docs/schemas.md),
설계 이유와 함정은 [docs/db-notes.md](docs/db-notes.md),
감가상각이 채워지는 방식은 [docs/da-pipeline.md](docs/da-pipeline.md) 참고.

## 필요한 키

`.env.example`을 `.env`로 복사한 뒤 채운다. 전부 무료 발급이다.

| 변수 | 발급처 | 용도 |
|---|---|---|
| `DART_API_KEY_1..N` | [OpenDART](https://opendart.fss.or.kr) | 공시 수집. 키당 일 20,000콜이라 여러 개 등록 가능 |
| `KRX_API_KEY` | [KRX Open API](https://openapi.krx.co.kr) | 시세 수집. 유가증권·코스닥·코넥스 "일별매매정보" 3종에 이용신청 필요 |
| `LLM_API_KEY` / `LLM_MODEL` / `LLM_BASE_URL` | OpenAI 호환 아무 곳 | 감가상각 LLM 파싱 (선택 — 안 쓰면 derived_llm_da만 못 돈다) |

DART 키를 늘리면 `docker-compose.yml`의 `AIRFLOW_VAR_DART_API_KEYS` 배열에도 추가한다.
`.env`를 고치면 `docker compose up -d`로 컨테이너를 재생성해야 반영된다.

## 실행

```bash
docker compose up -d
```

- Airflow UI: http://localhost:8080 (admin / admin)
- 웨어하우스 DB: localhost:5432 / db=dartdb (계정은 `.env`)

처음 켜면 DB 스키마(`db/init/01_schema.sql`)가 자동 적용되고, DAG는 paused
상태로 올라온다. UI에서 토글을 켜면 스케줄대로 돌기 시작한다. 첫 실행이 곧
전량 수집이다 — 공시는 2020년부터, 시세는 2020-01-02부터 채운다.

수동 트리거와 테스트:

```bash
# 회사 2곳만 테스트
docker compose exec airflow-scheduler airflow dags trigger dart_fin_stmt --conf '{"limit": 2}'

# 감가상각 LLM 파싱 (비용이 들어서 자동 스케줄에 안 넣음)
docker compose exec airflow-scheduler airflow dags trigger derived_llm_da

# DAG 문법 오류 확인
docker compose exec airflow-scheduler airflow dags list-import-errors
```

파이프라인의 동시성·속도 제한·재시도 동작은 [docs/airflow.md](docs/airflow.md) 참고.

## 로컬 개발

`dart/`·`db/`·`derived/`·`market/`은 Airflow에 의존하지 않는 순수 파이썬이라
컨테이너 없이도 돈다. 접속 호스트만 환경변수로 갈린다 (로컬 `DART_PG_HOST=localhost`,
컨테이너는 compose가 `dart-postgres`로 덮어씀).

```bash
uv sync
set -a && source .env && set +a
.venv/bin/pytest tests/
```

코드는 라이브 마운트라 저장하면 컨테이너에 바로 반영된다. 단, 큰 배치가 도는
중에는 공용 모듈을 고치지 말 것 — 쓰다 만 파일을 import한 태스크가 죽는다.

# DARTS

국내 상장사의 공시(DART)와 주가(KRX)를 매일 모아 PostgreSQL에 쌓고,
재무제표에서 EBITDA 같은 지표를 계산해 두는 데이터 파이프라인입니다.

Airflow 3.1.3과 PostgreSQL 17로 만들었고 `docker compose up -d` 한 줄로 뜹니다.

![파이프라인 구조](docs/architecture.svg)

## 하는 일

매일 아침 7시에 시작해서 아래 순서로 이어집니다.

1. DART에 등록된 회사 목록을 받습니다.
2. 상장사 기본 정보와, 새로 올라온 정기보고서(사업, 반기, 분기) 목록을 받습니다.
3. 보고서마다 원문과 재무제표를 받아 저장합니다.
4. 재무제표에서 매출, 영업이익, CAPEX, 순차입금, 감가상각, EBITDA를 계산합니다.

주가는 평일 아침 8시에 따로 받습니다.

앞 단계가 끝나면 다음 단계가 알아서 시작합니다. 각 단계는 아직 못 받은 것만 받기
때문에, 며칠 꺼 두었다가 켜도 밀린 만큼만 따라잡습니다.

## 쌓인 데이터

2020년부터 2026년 8월까지 모은 양입니다.

| 테이블 | 내용 | 규모 |
|---|---|---|
| dart.corp_list | DART에 등록된 모든 법인 | 11.9만 곳 |
| dart.company | 상장사 기본 정보 (업종, 결산월, 종목코드) | 3,930곳 |
| dart.report_meta | 정기보고서 목록과 수집 상태 | 8만 건 |
| dart.report_origin | 보고서 원문 XML (본문과 첨부 감사보고서) | 8만 건, 24GB |
| dart.fin_stmt | 재무제표 전체 계정 | 1,680만 행 |
| market.daily_stock | 종목별 일별 시세 | 442만 행 |
| derived.calc_metrics | 계산한 지표 | 11.5만 행 |
| derived.llm_da | LLM이 읽은 감가상각 값과 검증 기록 (보고서 × 연결·별도) | 8.7만 건 |

## 감가상각을 채우는 방법

이 프로젝트에서 가장 손이 많이 간 부분입니다.

EBITDA는 영업이익에 감가상각비를 더한 값입니다. 그런데 감가상각비는 공시에서
정해진 자리가 없습니다. 현금흐름표에 계정으로 적는 회사가 있고, 주석의 표 안에만
적는 회사가 있고, 분기보고서에는 아예 없는 경우도 많습니다. 현금흐름표만 보면
전체의 24%밖에 채워지지 않습니다.

그래서 믿을 만한 순서대로 네 가지 방법을 차례로 씁니다.

| 순서 | 방법 | 채워진 행 |
|---|---|---:|
| 1 | 현금흐름표에 적힌 값을 그대로 씁니다 | 27,840 |
| 2 | 보고서 원문 주석의 표를 LLM으로 읽습니다 | 65,643 |
| 3 | 같은 해 다른 분기의 값으로 계산합니다 | 278 |
| 4 | 연간 값을 분기 수만큼 나눕니다 | 17,667 |
| | 합계 (전체 114,739행의 97.1%) | 111,428 |

LLM은 연결재무제표 주석과 별도재무제표 주석을 따로 읽고, 표 앞에 적힌 단위도 함께
넘겨받습니다. 읽은 값은 그대로 쓰지 않습니다. 같은 해 연간 값이나 자산 규모와 비교해서
말이 되는 것만 받습니다. 단위를 잘못 읽으면 값이 천 배씩 틀리는데, 이런 값이 여기서
걸립니다. 85,486건을 읽어 65,647건이 통과했습니다. 이 중 28,484건은 비교할 연간 값이
없어 자산 규모로만 확인한 값이라, 크게 틀린 값은 걸러도 20~30% 어긋난 값까지 잡지는
못합니다.

값이 얼마나 맞는지는 현금흐름표 값이 있는 행으로 쟀습니다. 그 행의 정답을 가리고 같은
방법으로 다시 구해 비교하는 방식입니다. 분기와 연간이 서로 맞은 LLM 값은 89%가, 연간
LLM 값은 80%가, 자산 규모로만 확인한 분기 LLM 값은 56%가 정답과 20% 안으로 맞습니다.
전체로는 약 83%의 행이 정답과 20% 안일 것으로 봅니다
([docs/da-validation.md](docs/da-validation.md)).

어느 방법으로 채웠는지는 행마다 `da_source`에 남깁니다. 3번과 4번은 근사값이라
정확한 값만 필요하면 1번과 2번만 골라 쓰면 됩니다. 어느 방법으로도 구하지 못한
값은 0이 아니라 빈 값으로 둡니다. 0으로 채우면 EBITDA가 영업이익과 같아져서
틀린 줄도 모르게 되기 때문입니다.

LLM을 쓰지 않으면 25.5%, 쓰면 97.1%가 채워집니다 (2026년 12월 4일, Claude Haiku 5.5로 측정).
1번과 2번만 세면 81.5%입니다.
자세한 설명은 [docs/da-pipeline.md](docs/da-pipeline.md),
측정 기록은 [docs/da-coverage-run.md](docs/da-coverage-run.md)에 있습니다.

## 실행

### 1. 키 준비

`.env.example`을 `.env`로 복사하고 값을 채웁니다. 모두 무료로 발급됩니다.

| 변수 | 발급처 | 쓰는 곳 |
|---|---|---|
| `DART_API_KEY_1..N` | [OpenDART](https://opendart.fss.or.kr) | 공시 수집. 키 하나에 하루 2만 번까지라 여러 개를 넣을 수 있습니다 |
| `KRX_API_KEY` | [KRX Open API](https://openapi.krx.co.kr) | 주가 수집. 유가증권, 코스닥, 코넥스 "일별매매정보"에 각각 이용신청을 해야 합니다 |
| `LLM_API_KEY` `LLM_MODEL` `LLM_BASE_URL` | OpenAI 호환 API 또는 Claude API | 감가상각 LLM 추출. 없어도 나머지는 돕니다 |

DART 키를 8개 이상 쓰려면 `docker-compose.yml`의 `AIRFLOW_VAR_DART_API_KEYS`에도
추가합니다. `.env`를 고친 뒤에는 `docker compose up -d`를 다시 실행해야 반영됩니다.

### 2. 켜기

```bash
docker compose up -d
```

Airflow 화면은 http://localhost:8080 이고 계정은 `.env`에 적은 값입니다.

처음에는 모든 작업이 꺼져 있습니다. 화면에서 켜면 스케줄대로 돌기 시작합니다.
첫 실행에서는 2020년 자료부터 전부 받습니다. OpenDART에 하루 호출 한도가 있어서
키 개수에 따라 며칠 걸릴 수 있습니다.

데이터는 `.env`의 `DART_PG_*`에 적은 PostgreSQL에 쌓입니다. compose에 들어 있는
`dart-postgres` 컨테이너에 쌓으려면 override 파일을 같이 지정합니다.

```bash
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d
```

### 3. 직접 돌려 보기

```bash
# 회사 2곳만 시험 삼아 받기
docker compose exec airflow-scheduler airflow dags trigger dart_fin_stmt --conf '{"limit": 2}'

# 감가상각 LLM 추출. 비용이 들어서 스케줄에 넣지 않았고, 직접 실행할 때만 돕니다
docker compose exec airflow-scheduler airflow dags trigger derived_llm_da

# 작업 파일에 오류가 없는지 확인
docker compose exec airflow-scheduler airflow dags list-import-errors
```

## 폴더

```
dags/      Airflow 작업 정의. 순서, 스케줄, 재시도만 담습니다
dart/      OpenDART API 호출
market/    KRX API 호출
db/        테이블 정의와 저장
derived/   지표 계산 SQL, 원문 표 추출, LLM 호출
docs/      설계 문서
tests/     단위 테스트
```

`dags/` 밖의 코드는 Airflow 없이도 돕니다.

```bash
uv sync
set -a && source .env && set +a
.venv/bin/pytest tests/
```

코드 폴더가 컨테이너에 그대로 연결되어 있어서 저장하면 바로 반영됩니다.
큰 작업이 도는 중에 `dart/` `db/` `derived/` `market/`을 고치면, 쓰다 만 파일을
읽은 작업이 죽으니 끝난 뒤에 고치세요.

## 사용 기술

- Apache Airflow 3.1.3 (LocalExecutor)
- PostgreSQL 17.10
- Python 3.12 (requests, lxml, psycopg2)
- Docker Compose
- LLM: OpenAI 호환 API 또는 Claude API. 출력은 JSON 스키마로 고정합니다
- uv, pytest

## 문서

- [docs/airflow.md](docs/airflow.md): 작업이 이어지는 방식, 호출 속도 제한, 실패했을 때 동작
- [docs/schemas.md](docs/schemas.md): 테이블과 컬럼
- [docs/db-notes.md](docs/db-notes.md): 설계하면서 정한 것과 주의할 점
- [docs/da-pipeline.md](docs/da-pipeline.md): 감가상각을 채우는 방법
- [docs/da-coverage-run.md](docs/da-coverage-run.md): 감가상각 채움률 측정 기록

# DB 설계 노트 — 원본과 다른 점·함정·실측 근거

구조(컬럼·인덱스)는 [schemas.md](schemas.md), 정의는 [db/init/01_schema.sql](../db/init/01_schema.sql).
이 문서는 **왜 그렇게 설계됐는지**와 조용히 틀리기 쉬운 지점을 담는다.
근거는 대부분 이 레포를 구축하면서 직접 실측한 것이다.

---

## 0. 설계 원칙

1. **원본과 파생을 스키마로 분리한다.** `dart`는 OpenDART 미러만, `market`은
   시세 원천만, 파생은 `derived`에만 만든다. 원천이 다르면 스키마도 다르다.
2. **키는 하나로 통일한다.** 파생 행의 PK는 `(corp_code, bsns_year, reprt_code, fs_div)`.
   연간(11011)도 같은 테이블의 행일 뿐, 연간 전용 테이블은 만들지 않는다.
3. **저장은 누적 그대로, 가공은 조회 시.** 손익·현금흐름의 분기 값은 API가 주는
   누적(반기=6개월치)으로 저장한다. 순수 분기 차분·LTM·EV는 저장하지 않고
   쿼리로 계산한다 — 정정공시가 와도 연쇄 재계산이 없다.
4. **결정적 계산과 LLM 산출물을 다르게 취급한다.** SQL 계산(calc_metrics)은
   언제든 지우고 재생성 가능. LLM 산출물(llm_da)은 비싸므로 보존하고
   일괄 삭제하지 않는다.

---

## 1. 원본 API 응답에 없는 컬럼 — 우리가 추가한 것 일람

| 테이블 | 추가 컬럼 | 만드는 방법 |
|---|---|---|
| corp_list | `deleted_at` | 전문 스냅샷 diff — 전문에서 사라지면 마킹, 재등장하면 해제 (행 삭제 안 함) |
| report_meta | `pblntf_detail_ty` | 조회 조건 기록 (아직 미사용 — A001/A002/A003 분리 조회 시) |
| report_meta | `reprt_code`, `bsns_year` | **역채움** — fin_stmt 응답에 둘 다 들어 있어 추가 API 콜 없이 UPDATE |
| report_meta | `is_amended` | DB 생성 컬럼 `coalesce(rm,'') LIKE '%정%'` |
| report_meta | `doc_status`/`doc_err`, `fin_status`/`fin_err` | 원문·재무 수집 상태 — DAG가 pending만 집어가고 결과를 되적음 |
| fin_stmt | `fs_div` | **적재기 태깅** — 응답 행에 없다. 요청 파라미터를 행마다 붙임 (없으면 개별/연결 92종 키 충돌, 실측) |
| 전 테이블 | `fetched_at`/`updated_at` | 최초 수집 시각(갱신 안 함) / 트리거 자동 |
| derived.* | 전부 | 파생 — 5절 참조 |

공통 규칙 둘:

* **빈 문자열·`-`·`N/A`는 NULL로 적재.** OpenDART는 값이 없을 때 null이 아니라
  `""`를 준다. char(n)에 그대로 넣으면 공백 패딩돼 NULL 검사를 통과해 버린다.
  예외는 `fin_stmt.account_detail` — PK 일부라 NULL 불가, `-`(구분 없음)는 유효한 값.
* **UPSERT는 상태 컬럼을 건드리지 않는다.** `SET` 절에 원본 API 필드만 나열하므로
  재적재 때 doc_status/fin_status는 보존된다. 신규 행만 DEFAULT 'pending'.

---

## 2. report_meta의 함정들

### 🔴 report_nm을 파싱해 보고서 종류를 추정하면 틀린다

12월 결산사는 괄호 안 월로 추정이 되지만, 비12월 결산사(141곳)는 깨진다.
리츠는 결산기가 3개월이라 사업보고서가 연 4회 나온다:

```
삼성에프엔위탁관리부동산투자회사 (결산 01월)
  사업보고서 (2026.04)   사업보고서 (2026.01)
  사업보고서 (2025.10)   사업보고서 (2025.07)   ← 괄호 안 월이 종류를 알려주지 않는다
```

그래서 `reprt_code`/`bsns_year`는 파싱이 아니라 **fin_stmt 응답에서 역채움**한다
(응답 행에 rcept_no·reprt_code·bsns_year가 함께 온다). report_nm 파싱으로 채우지 말 것.

### rm은 조합문자다 — 절대 자르지 말 것

유/코/채/넥/공(시장 소관) · 연(연결 포함) · 정(정정신고) · 철(철회). 실제 값 예: `'정연'`.
한 글자로 잘라 저장하면 정정 이력이 통째로 사라진다.

`is_amended`의 coalesce가 반드시 필요하다: rm은 대부분 NULL이고
`NULL LIKE '%정%'`는 false가 아니라 **NULL** — `WHERE is_amended`와
`WHERE NOT is_amended` 어느 쪽에도 안 걸려 행이 조용히 사라진다 (실측 6행 중 1행).

### 수집 상태(doc/fin_status)를 왜 두는가

`not_available`은 API가 013(조회된 데이터 없음)·014(원문 파일 없음)를 준 것 —
**정상 응답이라 재시도하면 안 된다.** 리츠 등 특수법인은 4개 보고서코드 전부 013이 정상(실측).
이 구분이 없으면 "시도했는데 없음"과 "아직 시도 안 함"을 나눌 수 없어서,
누락이 생겼을 때 원인을 특정할 방법이 없어진다.

### rcept_no와 재무 조합은 1:1이 아니다

정정공시(전체의 10.7%, 8,616건) 때문에 같은 (회사×연도×보고서종류)에 rcept_no가
여러 개다(최다 14개). 재무 수집은 회사×연도범위 단위라 중복 콜은 없고, done 마킹은
원본·정정을 묶어서 한다. **fin_status='done'인데 자기 rcept_no가 fin_stmt에 없는
메타(대체된 원본)는 정상이다.**

### list.json 호출 제약 (실측)

| 항목 | 실측 |
|---|---|
| 기간 제한 | corp_code를 주면 없다. 없으면 3개월 (status 100) |
| pblntf_detail_ty | pblntf_ty와 함께 주면 무시된다. 단독으로 줘야 동작 |
| last_reprt_at | Y는 정정 전 원본을 제외 (실측 27건 vs N 31건) |
| 페이지 | page_count 최대 100. 페이지 사이 새 공시가 끼면 같은 rcept_no가 두 페이지에 — 수집기가 dedup |

---

## 3. corp_list · company

* **corp_list는 전문 스냅샷 diff로 동기화** — 신규 INSERT / 변경만 UPDATE / 사라지면
  `deleted_at` 마킹(소프트 삭제 — 언제 사라졌는지가 해산·말소 추정 근거). 변화 없는
  11.9만 행은 안 건드린다 (실측: 무변화 2회차 0건 갱신, 1.6초).
  안전장치: 삭제 마킹이 활성 행의 1% 초과 시 롤백 — corpCode 파서가 recover=True라
  손상 XML도 '부분 성공'할 수 있어서다.
* stock_code가 6자리가 아닌 법인 56건 실존 — NULL로 낮추되 행은 살린다.
* **company.induty_code는 2~5자 혼재가 API 원본 그대로다** (44/1,378/478/2,028) —
  적재기 잘못이 아니다. 비12월 결산 141곳, corp_cls='E'(상장폐지 등) 1,225곳(31%).
  company의 3.9천 사는 "현재 상장"이 아니라 "종목코드가 있(었)던 회사"다 —
  현재 상장은 Y/K/N 2,703곳.

---

## 4. report_origin · fin_stmt

* **document.xml은 XML이 아니라 ZIP을 준다** (corpCode.xml도). ZIP 해제 후
  utf-8→euc-kr→cp949 순서로 디코딩. 압축 해제 시 13배 (실측 526KB→6.78MB).
* 원문을 ZIP(bytea)이 아니라 **text로 저장하는 이유**: TOAST+lz4가 16.7~17.2%로
  압축해줘서(zip과 대등) 직접 LIKE/정규식 검색이 되는 이득이 크다.
* **원문 읽기는 `db.stream(batch=10~50)`** — 행당 수 MB라 기본 batch=1000이면
  1.7GB를 한 번에 받는다 (실측: query() 1,943MB vs stream() 28MB).
* **fin_stmt PK가 9컬럼인 근거** — 하나라도 빼면 실측으로 깨진다:
  `fs_div` 없으면 개별/연결 92종 충돌 · `account_nm`은 '-표준계정코드 미사용-' 행 때문 ·
  `account_detail` 없으면 자본변동표에서 가짜 중복 66.9만 그룹 ·
  `ord` 없으면 같은 이름·detail의 손익 항목이 충돌 (실측 00109693: 중단영업손익이
  ord 13/18/21에 다른 금액으로 3번 → 8키 중복 27종, 9키 0종).
* 분기·연간 보고서마다 같은 계정이 재등장하고 전기 값이 재작성될 수 있다 —
  **중복이 아니라 정보**다. 연말 확정치만 보려면 조회에서 `reprt_code='11011'`.
* CF 상각 계정은 `dart_` 접두 변형이 `ifrs-full_`보다 흔하다 (729곳 vs 651곳) —
  화이트리스트에서 빼면 커버리지가 절반이 된다 (실측 11,881→26,320행).

---

## 5. derived — 파생 컬럼을 만드는 방식

계정 화이트리스트(어떤 account_id를 합산하는가)와 산식의 구현은 전부
`derived/sql.py`에 있다. 여기는 규칙과 함정만.

### calc_metrics (계산 파생지표)

* **계정 화이트리스트 합산** — fin_stmt에서 특정 account_id들을 SUM.
  매출은 오태깅 대응 COALESCE 체인:
  Revenue → OperatingRevenue → RevenueFromContracts → GrossProfit('영업수익') → 미사용+'매출액'
  (`ifrs-full_Revenue` 없이 GrossProfit에 '영업수익'으로 태깅한 기업이 실존).
* 금액 규칙: 손익·CF는 `coalesce(thstrm_add_amount, thstrm_amount)`(누적 우선),
  BS는 `thstrm_amount`(잔액). `sj_div`를 항상 명시 — 자본변동표(SCE)가 같은
  계정을 재사용해서 필터 없이는 오염된다.
* **순차입금이 둘인 이유**: 리스부채를 기타금융부채에 묻는 기업이 다수
  (포스코인터내셔널 실측), 반례(두산로보틱스 풋옵션 부채)도 있다. 그래서
  `net_debt`(차입−현금)와 `net_debt_incl`(+기타금융부채, 보수적 기본값)을 둘 다 둔다.
* **연결(CFS)·별도(OFS)를 한 회사 안에서 섞지 말 것**: 행은 둘 다 저장하되,
  소비 쿼리에서 "연결 우선, 없으면 별도" 폴백으로 한 기준만 골라 쓴다.
  LTM처럼 여러 기간을 잇는 계산에서 기준이 섞이면 값이 무의미해진다.
* **LTM용 과거 분기 행을 지우지 말 것**: LTM = 직전 연간 + 앵커분기 누적 −
  전년 동기 누적. 전년 동기 행을 정리하면 전 종목 LTM이 공란이 된다.
* **감가상각(da)은 4단계 사다리로 채운다** — 케이스와 파싱 순서는
  [da-pipeline.md](da-pipeline.md)에 따로 정리했다. 전무하면 NULL —
  **0 간주 금지, "산출 불가"로 표기**.
* 확정 정의는 하나: `ebitda_op = 영업이익 + da`, `net_debt_incl = net_debt + other_fin_liab`.
* 채움 태스크는 **직렬** — 같은 테이블을 병렬 UPDATE하면 deadlock (실측).

### llm_da (LLM 감가상각 추출)

파싱 절차·게이트·재파싱 규칙은 [da-pipeline.md](da-pipeline.md) 참조.
설계 관점에서 중요한 것만:

* 원문 1건 = 행 1건 (PK rcept_no). LLM 산출물은 재계산이 비싸므로 **증분만
  추가하고 일괄 삭제하지 않는다.** 기각된 값도 남긴다 — 밴드를 바꾸면 재판정 가능.
* 판정 근거(gate_basis)·비율(gate_ratio)·출처 섹션(src_titles)·모델(model)을
  행마다 기록한다. "왜 이 값이 채택/기각됐나"를 나중에 추적하기 위해서다.
* `parse_attempts`로 건당 파싱 시도 횟수를 세고, 기각분 재파싱은 3회까지만 —
  같은 건에 무한 재과금하지 않기 위한 방어선.

---

## 6. market 스키마 (시세)

소스는 KRX Open API(openapi.krx.co.kr) 일별매매정보 3종 —
유가증권 stk_bydd_trd · 코스닥 ksq_bydd_trd · 코넥스 knx_bydd_trd.
인증키는 헤더 `AUTH_KEY`로 보내고, 키 발급과 별개로 **서비스마다 이용신청**이
필요하다. **전일(T-1)까지만 제공**이라 수집은 평일 아침에 전일을 채운다.

* **증분 자가치유**: 수집 시작일이 항상 `max(trade_date)+1`, 종료일은 어제(T-1)
  — 며칠 죽어 있어도 다음 실행이 따라잡는다. 휴장일은 빈 응답이고, 로그의
  "시도 > 적재" 차이는 실패가 아니라 평일 공휴일 수다.
  실측 (2026-08-26 기준일): 3시장 2,875종목 (KOSPI 944 · KOSDAQ 1,823 · KONEX 108).
* **종가는 원본가** — 시총·PER에는 이게 맞다. 시계열 수익률에는 수정주가가
  필요한데 이 소스엔 없다 (추후 `adj_factor` 컬럼 예정 자리).
* **시총·상장주식수는 소스 제공값을 그대로 저장** — 직접 곱하지 않는다.
  `market_cap ≈ close × listed_shares`가 교차검증이 된다.
* 밸류에이션 조인 경로: `daily_stock.stock_code = dart.company.stock_code
  → corp_code → derived.calc_metrics`. 시세에는 우선주 등 company에 없는
  종목코드도 들어 있다 (실측 172종목) — 조인 시 자연히 걸러진다.

---

## 7. 스키마 문서 검증

schemas.md와 실제가 어긋났는지 확인:

```bash
docker compose exec dart-postgres psql -U dart -d dartdb -c "
SELECT n.nspname||'.'||c.relname AS 테이블, count(*) AS 컬럼
  FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
  JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
 WHERE n.nspname IN ('dart','derived','market') AND c.relkind = 'r'
 GROUP BY 1 ORDER BY 1"
```

기대값 · dart: company 19 / corp_list 7 / fin_stmt 24 / report_meta 19 / report_origin 6
· derived: calc_metrics 20 / llm_da 21 · market: daily_stock 14

스키마 파일만 검증하려면 임시 컨테이너에 적용한다 (지금 DB를 건드리지 않는다):

```bash
docker run -d --name schema-test -e POSTGRES_USER=dart -e POSTGRES_PASSWORD=test \
  -e POSTGRES_DB=dartdb postgres:17.10-alpine -c default_toast_compression=lz4
sleep 8
docker exec -i schema-test psql -U dart -d dartdb -v ON_ERROR_STOP=1 < db/init/01_schema.sql
docker rm -f schema-test
```

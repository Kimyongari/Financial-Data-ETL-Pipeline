# 스키마 레퍼런스

마지막 갱신 · 2026-08-27 · dart 5개 + derived 2개 + market 1개 (행수는 실측)

**이 문서는 구조만 담는다** — 테이블·컬럼·인덱스. 진짜 정의는
[db/init/01_schema.sql](../db/init/01_schema.sql) 이고, 둘이 어긋나면 SQL 이 맞다.
설계 이유·함정·실측 근거는 [db-notes.md](db-notes.md), 감가상각 채움 방식은
[da-pipeline.md](da-pipeline.md) 에 있다.

| 스키마 | 테이블 | 원본/입력 | 단위 | 행수 |
|---|---|---|---|---:|
| dart | [`corp_list`](#dartcorp_list-전체-법인-목록) | corpCode.xml | 법인 1행 | 118,767 |
| dart | [`company`](#dartcompany-상장사-개황) | company.json | 회사 1행 | 3,930 |
| dart | [`report_meta`](#dartreport_meta-공시-목록) | list.json | 공시 1행 | 80,205 |
| dart | [`report_origin`](#dartreport_origin-공시-원문) | document.xml | 공시 1행 | 79,822 |
| dart | [`fin_stmt`](#dartfin_stmt-재무제표-전계정) | fnlttSinglAcntAll.json | 계정 1행 | 16,798,391 |
| derived | [`calc_metrics`](#derivedcalc_metrics-계산-파생지표) | fin_stmt 계산 | 회사×연도×보고서×기준 1행 | 114,724 |
| derived | [`llm_da`](#derivedllm_da-llm-감가상각-추출) | report_origin LLM 파싱 | 원문 1행 | 13,772 |
| market | [`daily_stock`](#marketdaily_stock-일별-시세) | KRX Open API 일별매매정보 3종 | 종목×거래일 1행 | 4,414,745 |

공통: 컬럼명은 OpenDART 응답키 그대로. 빈 문자열·`-` 는 NULL 로 적재
(예외: `fin_stmt.account_detail`). 모든 테이블에 `fetched_at`(최초 수집,
갱신 안 함)·`updated_at`(BEFORE UPDATE 트리거 자동).

---

## dart.corp_list — 전체 법인 목록

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | corp_code | char(8) | **PK** · `^\d{8}$` | DART 고유번호 |
| 2 | corp_name | text | NOT NULL | 정식 법인명 |
| 3 | stock_code | char(6) | `^\d{6}$` | NULL = 비상장 |
| 4 | modify_date | date | | 법인개황 최종변경일 |
| 5 | deleted_at | timestamptz | | 전문에서 사라진 시점. NULL = 현존 |
| 6 | fetched_at | timestamptz | NOT NULL | |
| 7 | updated_at | timestamptz | NOT NULL | |

```
corp_list_pkey             (corp_code)
corp_list_corp_name_idx    (corp_name)
corp_list_stock_code_idx   (stock_code) WHERE stock_code IS NOT NULL
```

## dart.company — 상장사 개황

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | corp_code | char(8) | **PK** · `^\d{8}$` | DART 고유번호 |
| 2 | corp_name | text | NOT NULL | 정식 법인명 |
| 3 | corp_name_eng | text | | 영문명 |
| 4 | stock_name | text | | 종목명 |
| 5 | stock_code | char(6) | `^\d{6}$` | 종목코드 |
| 6 | ceo_nm | text | | 대표자명 |
| 7 | corp_cls | char(1) | Y/K/N/E | 유가/코스닥/코넥스/기타 |
| 8 | jurir_no | char(13) | | 법인등록번호 |
| 9 | bizr_no | char(10) | | 사업자등록번호 |
| 10 | adres | text | | 주소 |
| 11 | hm_url | text | | 홈페이지 |
| 12 | ir_url | text | | IR |
| 13 | phn_no | text | | 전화 |
| 14 | fax_no | text | | 팩스 |
| 15 | induty_code | text | | 업종코드 (KSIC, 2~5자 혼재) |
| 16 | est_dt | date | | 설립일 |
| 17 | acc_mt | char(2) | 01~12 | 결산월 |
| 18 | fetched_at | timestamptz | NOT NULL | |
| 19 | updated_at | timestamptz | NOT NULL | |

```
company_pkey                (corp_code)
company_stock_code_idx      (stock_code) WHERE stock_code IS NOT NULL
company_induty_code_idx     (induty_code) WHERE induty_code IS NOT NULL
```

## dart.report_meta — 공시 목록

원문·재무 수집의 관제탑: `doc_status`/`fin_status` 가 뒤 두 테이블의 수집 상태를 관리한다.

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | rcept_no | char(14) | **PK** · `^\d{14}$` | 접수번호 |
| 2 | corp_code | char(8) | NOT NULL | 회사 |
| 3 | corp_cls | char(1) | Y/K/N/E | 시장 구분 |
| 4 | corp_name | text | NOT NULL | 회사명 (접수 당시) |
| 5 | stock_code | char(6) | | 종목코드 |
| 6 | report_nm | text | NOT NULL | 보고서명 — 파싱 금지 ([이유](db-notes.md)) |
| 7 | flr_nm | text | | 제출인 |
| 8 | rcept_dt | date | NOT NULL | 접수일 |
| 9 | rm | text | | 비고 조합문자 (유/코/채/넥/공/연/정/철) |
| 10 | pblntf_detail_ty | char(4) | A001/A002/A003 | 조회 조건 기록 |
| 11 | reprt_code | char(5) | 11011~11014 | 재무 API 코드 (역채움) |
| 12 | bsns_year | smallint | 1990~2100 | 사업연도 (역채움) |
| 13 | is_amended | boolean | NOT NULL, 생성 컬럼 | `coalesce(rm,'') LIKE '%정%'` |
| 14 | doc_status | text | pending/done/not_available/failed | 원문 수집 상태 |
| 15 | fin_status | text | 〃 | 재무 수집 상태 |
| 16 | doc_err | text | | 원문 실패 사유 |
| 17 | fin_err | text | | 재무 실패 사유 |
| 18 | fetched_at | timestamptz | NOT NULL | |
| 19 | updated_at | timestamptz | NOT NULL | |

```
report_meta_pkey            (rcept_no)
report_meta_corp_dt_idx     (corp_code, rcept_dt DESC)
report_meta_rcept_dt_idx    (rcept_dt)
report_meta_doc_pending_idx (rcept_no) WHERE doc_status <> 'done'
report_meta_fin_pending_idx (rcept_no) WHERE fin_status <> 'done'
report_meta_fin_key_idx     (corp_code, bsns_year, reprt_code) WHERE reprt_code IS NOT NULL
```

## dart.report_origin — 공시 원문

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | rcept_no | char(14) | **PK** · FK→report_meta | 접수번호 |
| 2 | rcept_dt | date | NOT NULL | 접수일 |
| 3 | report_nm | text | NOT NULL | 보고서명 |
| 4 | file_cts | text | NOT NULL | 원문 XML 전체 (TOAST·lz4) |
| 5 | fetched_at | timestamptz | NOT NULL | |
| 6 | updated_at | timestamptz | NOT NULL | |

```
report_origin_pkey          (rcept_no)
report_origin_rcept_dt_idx  (rcept_dt)
```

## dart.fin_stmt — 재무제표 전계정

세로형(계정당 1행). 복합 PK 9컬럼 (근거: [db-notes.md](db-notes.md)).

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | corp_code | char(8) | **PK 1/9** | 회사 |
| 2 | bsns_year | smallint | **PK 2/9** · 2015~2100 | 사업연도 |
| 3 | reprt_code | char(5) | **PK 3/9** · 11011~11014 | 연간/반기/1Q/3Q |
| 4 | fs_div | char(3) | **PK 4/9** · OFS/CFS | 별도/연결 (적재기 태깅) |
| 5 | sj_div | text | **PK 5/9** · BS/IS/CIS/CF/SCE | 재무제표 구분 |
| 6 | account_id | text | **PK 6/9** | 표준계정코드 |
| 7 | account_nm | text | **PK 7/9** | 계정명 |
| 8 | account_detail | text | **PK 8/9** · NOT NULL | 계정 상세 (`-` 그대로 저장) |
| 9 | ord | integer | **PK 9/9** | 표시 순서 |
| 10 | rcept_no | char(14) | NOT NULL | 출처 보고서 (FK 아님) |
| 11 | sj_nm | text | | 재무제표명 |
| 12 | thstrm_nm | text | | 당기 라벨 |
| 13 | thstrm_amount | numeric | | 당기 금액 |
| 14 | thstrm_add_amount | numeric | | 당기 누적 (분기 손익) |
| 15 | frmtrm_nm | text | | 전기 라벨 |
| 16 | frmtrm_amount | numeric | | 전기 금액 |
| 17 | frmtrm_q_nm | text | | 전기 동일분기 라벨 |
| 18 | frmtrm_q_amount | numeric | | 전기 동일분기 금액 |
| 19 | frmtrm_add_amount | numeric | | 전기 누적 |
| 20 | bfefrmtrm_nm | text | | 전전기 라벨 |
| 21 | bfefrmtrm_amount | numeric | | 전전기 금액 |
| 22 | currency | text | | 통화 |
| 23 | fetched_at | timestamptz | NOT NULL | |
| 24 | updated_at | timestamptz | NOT NULL | |

```
fin_stmt_pkey               (복합 PK 9컬럼)
fin_stmt_rcept_no_idx       (rcept_no)
```

## derived.calc_metrics — 계산 파생지표

fin_stmt 에서 SQL 로 계산 (전량 재생성 가능). 산식 구현은 derived/sql.py, 감가상각 채움은 [da-pipeline.md](da-pipeline.md).

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | corp_code | char(8) | **PK 1/4** | 회사 |
| 2 | bsns_year | smallint | **PK 2/4** | 사업연도 |
| 3 | reprt_code | char(5) | **PK 3/4** · 11011~11014 | 보고서 (연간 포함) |
| 4 | fs_div | char(3) | **PK 4/4** · OFS/CFS | 별도/연결 |
| 5 | revenue | numeric | | 매출 (누적) |
| 6 | net_income | numeric | | 순이익 (누적) |
| 7 | ebit_op | numeric | | 영업이익 (누적) |
| 8 | capex | numeric | | 유형+무형 취득 (누적) |
| 9 | net_capex | numeric | | capex − 유형처분 |
| 10 | debt | numeric | | 이자발생부채 잔액 (리스 포함) |
| 11 | cash | numeric | | 현금성 잔액 |
| 12 | other_fin_liab | numeric | | 기타금융부채 잔액 |
| 13 | net_debt | numeric | | debt − cash |
| 14 | net_debt_incl | numeric | | 확정 순차입금 (= net_debt + other_fin_liab) |
| 15 | da | numeric | | 감가상각+상각 (NULL = 산출 불가) |
| 16 | da_source | text | fca/llm/diff/approx | da 출처 |
| 17 | ebitda_op | numeric | | 확정 EBITDA (= ebit_op + da) |
| 18 | nci | numeric | | 비지배지분 잔액 |
| 19 | built_at | timestamptz | NOT NULL | 행 생성 시각 |
| 20 | updated_at | timestamptz | NOT NULL | |

```
calc_metrics_pkey           (corp_code, bsns_year, reprt_code, fs_div)
```

## derived.llm_da — LLM 감가상각 추출

report_origin 을 LLM 으로 파싱한 원천 (보존 — 일괄 삭제 금지). 절차: [db-notes.md](db-notes.md).

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | rcept_no | char(14) | **PK** | 파싱한 원문 |
| 2 | corp_code | char(8) | NOT NULL | 회사 |
| 3 | bsns_year | smallint | | 사업연도 |
| 4 | reprt_code | char(5) | | 보고서 코드 |
| 5 | fs_div | char(3) | OFS/CFS | 읽은 표의 기준 |
| 6 | da_ppe | numeric | | 유형자산 감가상각비 (표 원값) |
| 7 | da_intang | numeric | | 무형자산 상각비 (표 원값) |
| 8 | da_rou | numeric | | 사용권자산 상각비 (표 원값) |
| 9 | da_invprop | numeric | | 투자부동산 상각비 (표 원값) |
| 10 | unit | text | 원/천원/백만원 | 표의 단위 (환산은 반영 SQL) |
| 11 | gate_passed | boolean | | 산술 게이트 통과 여부 |
| 12 | gate_ratio | numeric | | 기대값 대비 비율 |
| 13 | gate_basis | text | asset_scale/annual_fca/annual_llm/timeseries | 판정 근거 |
| 14 | parse_status | text | pending/done/no_table/failed | 파싱 상태 |
| 15 | parse_attempts | smallint | NOT NULL, 기본 0 | 파싱 시도 횟수 (기각 재파싱 상한 판정) |
| 16 | parse_err | text | | 실패 사유 |
| 17 | src_titles | text | | 값을 뽑은 원문 섹션 (출처 추적) |
| 18 | model | text | | 파싱 모델 |
| 19 | parsed_at | timestamptz | | 파싱 시각 |
| 20 | fetched_at | timestamptz | NOT NULL | |
| 21 | updated_at | timestamptz | NOT NULL | |

```
llm_da_pkey                 (rcept_no)
llm_da_parse_status_idx     (parse_status) WHERE parse_status = 'pending'
llm_da_keys_idx             (corp_code, bsns_year, reprt_code)
```

---

## market.daily_stock — 일별 시세

KRX Open API 일별매매정보(유가증권·코스닥·코넥스 3개 엔드포인트) 미러.
종목×거래일 1행 스냅샷 — 휴장일은 행이 없다. 절차·함정: [db-notes.md](db-notes.md).

| # | 컬럼 | 타입 | 제약 | 설명 |
|--:|---|---|---|---|
| 1 | stock_code | char(6) | **PK** | 종목코드 (0패딩, dart.company 와 조인) |
| 2 | trade_date | date | **PK** | 거래일 (BAS_DD) |
| 3 | itms_nm | text | | 종목명 (소스 원본 — 검수용) |
| 4 | market | text | | KOSPI / KOSDAQ / KONEX |
| 5 | open | numeric | | 시가 |
| 6 | high | numeric | | 고가 |
| 7 | low | numeric | | 저가 |
| 8 | close | numeric | | 종가 — 지표 기준가. **수정주가 아님** |
| 9 | volume | bigint | | 거래량 (0 + 종가 존재 = 거래정지 기준가) |
| 10 | trade_value | numeric | | 거래대금 |
| 11 | listed_shares | bigint | | 상장주식수 그날 스냅샷 |
| 12 | market_cap | numeric | | 시가총액 (소스 제공값, 교차검증용) |
| 13 | fetched_at | timestamptz | NOT NULL | |
| 14 | updated_at | timestamptz | NOT NULL | |

```
daily_stock_pkey        (stock_code, trade_date)
daily_stock_date_idx    (trade_date)
```

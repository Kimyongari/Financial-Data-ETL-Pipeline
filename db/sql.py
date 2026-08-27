"""모든 SQL 문장을 한곳에 모은다.

DAG·스크립트에는 SQL 을 직접 쓰지 않는다 — 여기 상수를 repo 의 함수를 통해
쓴다. 어떤 쿼리가 어디서 도는지 이 파일 하나로 파악하기 위함이다.

UPSERT 규칙 (모든 테이블 공통)
    * PK 로 ON CONFLICT — 재적재가 멱등이어야 한다. PK 없이 적재하면
      재시도·재실행 때마다 중복 행이 조용히 쌓인다.
    * fetched_at 은 갱신하지 않는다 — '최초 수집 시각'이라는 뜻을 지킨다.
    * updated_at 은 BEFORE UPDATE 트리거가 자동으로 now() 로 채운다.
    * RETURNING (xmax = 0) 은 그 행이 INSERT 였는지 UPDATE 였는지 구분하는
      관용구다 (신규/갱신 집계용).
"""
from __future__ import annotations

from dart.normalize import COLUMNS as COMPANY_COLUMNS
from dart.normalize import REPORT_META_COLUMNS, REPORT_ORIGIN_COLUMNS
from market.client import COLUMNS as DAILY_STOCK_COLUMNS


def _upsert(table: str, columns: tuple[str, ...], key: str | tuple[str, ...]) -> str:
    """PK 충돌 시 갱신하는 UPSERT 문을 만든다 (execute_values 용 VALUES %s).

    key 는 단일 컬럼명 또는 복합 PK 컬럼 튜플."""
    keys = (key,) if isinstance(key, str) else tuple(key)
    update_set = ",\n            ".join(
        f"{c} = EXCLUDED.{c}" for c in columns if c not in keys
    )
    return f"""
INSERT INTO {table} ({", ".join(columns)})
VALUES %s
ON CONFLICT ({", ".join(keys)}) DO UPDATE SET
            {update_set}
RETURNING (xmax = 0) AS inserted
"""


# ─────────────────────────────────────────────────────────────────────────────
#  dart.company  ← company.json
# ─────────────────────────────────────────────────────────────────────────────

# 적재 컬럼 순서는 dart/normalize.py 의 COLUMNS 가 단일 출처다
# (normalize_company 가 만드는 튜플과 반드시 일치해야 하므로).
COMPANY_UPSERT = _upsert(
    table = "dart.company", columns = COMPANY_COLUMNS, key = "corp_code",
)

# 적재 결과 확인용 요약
COMPANY_COUNTS = """
SELECT count(*),
       count(stock_code),
       count(*) FILTER (WHERE corp_cls IN ('Y','K','N')),
       count(*) FILTER (WHERE updated_at > fetched_at),
       max(updated_at)
  FROM dart.company
"""

# 보고서 수집 대상 목록. ORDER BY 는 배치 분할을 결정적으로 만들기 위함이다.
COMPANY_CODES = """
SELECT corp_code, corp_name
  FROM dart.company
 ORDER BY corp_code
"""

# company.json 수집 대상 — corp_list 에서 현존 상장사만.
# corpCode.xml 을 다시 부르지 않고 corp_list 테이블을 읽는다 (dart_corp_list 가 먼저 동기화).
CORP_LIST_LISTED = """
SELECT corp_code
  FROM dart.corp_list
 WHERE stock_code IS NOT NULL
   AND deleted_at IS NULL
 ORDER BY corp_code
"""


# ─────────────────────────────────────────────────────────────────────────────
#  dart.report_meta  ← list.json
# ─────────────────────────────────────────────────────────────────────────────

# 컬럼 순서의 단일 출처는 dart/normalize.py 의 REPORT_META_COLUMNS 다
# (normalize_report_meta 가 만드는 튜플과 반드시 일치해야 하므로).
# 파생(reprt_code 등)·상태(doc_status 등) 컬럼은 적재 시점에 건드리지 않는다.
REPORT_META_UPSERT = _upsert(
    table = "dart.report_meta", columns = REPORT_META_COLUMNS, key = "rcept_no",
)

# 이미 메타가 적재된 접수번호 — 재수집 대상 계산용
REPORT_META_RCEPT_NOS = "SELECT rcept_no FROM dart.report_meta"

# 원문을 아직 안 받은 보고서 — doc_status 가 수집 상태의 단일 출처다.
# rcept_no 집합 차집합으로 계산하지 않는 이유: 실패('failed')와 원문 없음
# ('not_available')을 구분해 남겨야 재시도 대상을 알 수 있기 때문이다.
REPORT_META_PENDING_DOCS = """
SELECT rcept_no, rcept_dt, report_nm
  FROM dart.report_meta
 WHERE corp_code = ANY(%s)
   AND doc_status = 'pending'
 ORDER BY rcept_no
"""

# 원문 수집 결과 기록. executemany 용 — (status, err, rcept_no) 순.
REPORT_DOC_STATUS_UPDATE = """
UPDATE dart.report_meta
   SET doc_status = %s, doc_err = %s
 WHERE rcept_no = %s
"""

# 적재 결과 확인용 요약
REPORT_COUNTS = """
SELECT count(*),
       count(*) FILTER (WHERE is_amended),
       count(DISTINCT corp_code),
       count(*) FILTER (WHERE doc_status = 'done'),
       count(*) FILTER (WHERE doc_status = 'pending'),
       count(*) FILTER (WHERE doc_status = 'not_available'),
       count(*) FILTER (WHERE doc_status = 'failed'),
       count(*) FILTER (WHERE fin_status = 'done'),
       count(*) FILTER (WHERE fin_status = 'pending'),
       count(*) FILTER (WHERE fin_status = 'not_available'),
       count(*) FILTER (WHERE fin_status = 'failed'),
       (SELECT count(*) FROM dart.report_origin)
  FROM dart.report_meta
"""


# ─────────────────────────────────────────────────────────────────────────────
#  dart.report_origin  ← document.xml
# ─────────────────────────────────────────────────────────────────────────────

# 컬럼 순서의 단일 출처는 dart/normalize.py 의 REPORT_ORIGIN_COLUMNS 다
# (dart.datas.get_report() 가 돌려주는 dict 의 키와도 같다).
REPORT_ORIGIN_UPSERT = _upsert(
    table = "dart.report_origin", columns = REPORT_ORIGIN_COLUMNS, key = "rcept_no",
)

# 원문 수집이 필요한 회사만 — 매일 도는 DAG 가 전 회사를 훑지 않게 한다
CORPS_WITH_PENDING_DOCS = """
SELECT DISTINCT corp_code
  FROM dart.report_meta
 WHERE doc_status = 'pending'
 ORDER BY corp_code
"""

# 원문이 이미 적재된 접수번호
REPORT_ORIGIN_RCEPT_NOS = "SELECT rcept_no FROM dart.report_origin"

# 원문 전체 순회 — file_cts 가 행당 수 MB 라 반드시 stream(batch=10~50) 으로 읽는다
REPORT_ORIGIN_ALL = """
SELECT rcept_no, rcept_dt, report_nm, file_cts
  FROM dart.report_origin
"""


# ─────────────────────────────────────────────────────────────────────────────
#  dart.corp_list  ← corpCode.xml (전문 스냅샷 diff 동기화)
#
#  전문 약 11.9만 행을 매번 UPSERT 하면 변화 없는 행까지 전부 새 버전으로
#  다시 쓰여(dead tuple) autovacuum 부담이 된다. 그래서 임시 테이블에 스냅샷을
#  부은 뒤, 실제 테이블에는 신규·변경·삭제분만 닿는 세 문장을 쓴다.
#  세 구문은 반드시 **같은 트랜잭션**에서 실행한다 (TEMP ... ON COMMIT DROP).
# ─────────────────────────────────────────────────────────────────────────────

CORP_LIST_STAGING_DDL = """
CREATE TEMP TABLE corp_snapshot (
    corp_code   char(8) PRIMARY KEY,
    corp_name   text    NOT NULL,
    stock_code  char(6),
    modify_date date
) ON COMMIT DROP
"""

CORP_LIST_STAGING_INSERT = """
INSERT INTO corp_snapshot (corp_code, corp_name, stock_code, modify_date) VALUES %s
"""

# 신규는 INSERT, 값이 바뀌었거나 삭제 마킹됐던 행만 UPDATE(재등장 복원 포함).
# WHERE 가드 덕에 변화 없는 행은 손대지 않는다 — IS DISTINCT FROM 은
# NULL 끼리도 '같다'로 비교하므로 NULL 컬럼 때문에 매번 갱신되는 일이 없다.
CORP_LIST_MERGE = """
INSERT INTO dart.corp_list AS t (corp_code, corp_name, stock_code, modify_date)
SELECT corp_code, corp_name, stock_code, modify_date
  FROM corp_snapshot
ON CONFLICT (corp_code) DO UPDATE SET
    corp_name   = EXCLUDED.corp_name,
    stock_code  = EXCLUDED.stock_code,
    modify_date = EXCLUDED.modify_date,
    deleted_at  = NULL
WHERE (t.corp_name, t.stock_code, t.modify_date) IS DISTINCT FROM
      (EXCLUDED.corp_name, EXCLUDED.stock_code, EXCLUDED.modify_date)
   OR t.deleted_at IS NOT NULL
RETURNING (xmax = 0) AS inserted
"""

# 이번 전문에 없는 법인을 소프트 삭제. 행은 지우지 않는다 —
# 사라진 시점 자체가 정보고, report_meta 조인 대상이 될 수 있다.
CORP_LIST_MARK_DELETED = """
UPDATE dart.corp_list t
   SET deleted_at = now()
 WHERE t.deleted_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM corp_snapshot s WHERE s.corp_code = t.corp_code)
"""

# 동기화 결과 확인용 요약
CORP_LIST_COUNTS = """
SELECT count(*),
       count(*) FILTER (WHERE deleted_at IS NULL),
       count(*) FILTER (WHERE stock_code IS NOT NULL AND deleted_at IS NULL),
       count(*) FILTER (WHERE deleted_at IS NOT NULL)
  FROM dart.corp_list
"""


# ─────────────────────────────────────────────────────────────────────────────
#  dart.fin_stmt  ← fnlttSinglAcntAll.json
# ─────────────────────────────────────────────────────────────────────────────

from dart.normalize import FIN_STMT_COLUMNS  # noqa: E402  (컬럼 순서의 단일 출처)

# 복합 PK 9컬럼(8키 + ord)이 충돌 기준. 금액이 정정으로 바뀌면 값 컬럼들이 갱신된다.
# ord 가 키인 이유: 같은 이름·detail 의 줄이 손익계산서 여러 위치에 실존한다
# (실측 00109693 — 8키만으론 중복 27종, +ord 면 0종).
FIN_STMT_UPSERT = _upsert(
    table = "dart.fin_stmt",
    columns = FIN_STMT_COLUMNS,
    key = FIN_STMT_COLUMNS[:8] + ("ord",),
)

# 재무제표를 아직 안 받은 보고서 — fin_status 가 수집 상태의 단일 출처.
# 여기서 나온 rcept_dt 연도로 (bsns_year × reprt × fs_div) 조합을 좁힌다.
# 눈감고 전 조합을 돌면 회사당 56콜 × 3,929곳 ≈ 22만 콜(일일 예산의 2.75배)이다.
REPORT_META_PENDING_FINS = """
SELECT corp_code, corp_name, rcept_no, rcept_dt
  FROM dart.report_meta
 WHERE corp_code = ANY(%s)
   AND fin_status = 'pending'
 ORDER BY corp_code, rcept_no
"""

# 재무 수집이 필요한 회사만
CORPS_WITH_PENDING_FINS = """
SELECT DISTINCT corp_code
  FROM dart.report_meta
 WHERE fin_status = 'pending'
 ORDER BY corp_code
"""

# report_meta 의 reprt_code/bsns_year 역채움 — fin_stmt 응답에 둘 다 들어 있어
# 추가 API 콜 없이 채울 수 있다 (report_nm 파싱은 금지 규칙이라 이게 유일한 경로).
# DISTINCT ON: 한 rcept_no 는 하나의 (reprt_code, bsns_year) 에 속한다.
META_KEYS_BACKFILL = """
UPDATE dart.report_meta m
   SET reprt_code = f.reprt_code,
       bsns_year  = f.bsns_year
  FROM (SELECT DISTINCT ON (rcept_no) rcept_no, reprt_code, bsns_year
          FROM dart.fin_stmt
         WHERE corp_code = ANY(%s)) f
 WHERE m.rcept_no = f.rcept_no
   AND (m.reprt_code IS DISTINCT FROM f.reprt_code
        OR m.bsns_year IS DISTINCT FROM f.bsns_year)
"""

# 재무 수집 결과 기록. executemany 용 — (status, err, rcept_no) 순.
REPORT_FIN_STATUS_UPDATE = """
UPDATE dart.report_meta
   SET fin_status = %s, fin_err = %s
 WHERE rcept_no = %s
"""

# 적재 결과 확인용 요약
FIN_STMT_COUNTS = """
SELECT (SELECT count(*) FROM dart.fin_stmt),
       (SELECT count(DISTINCT corp_code) FROM dart.fin_stmt),
       (SELECT count(*) FROM dart.report_meta WHERE fin_status = 'pending'),
       (SELECT count(*) FROM dart.report_meta WHERE fin_status = 'done'),
       (SELECT count(*) FROM dart.report_meta WHERE fin_status = 'not_available'),
       (SELECT count(*) FROM dart.report_meta WHERE fin_status = 'failed')
"""


# ─────────────────────────────────────────────────────────────────────────────
#  market.daily_stock  ← getStockPriceInfo (일별 전 종목 시세)
# ─────────────────────────────────────────────────────────────────────────────

# 컬럼 순서의 단일 출처는 market/client.py 의 COLUMNS 다
DAILY_STOCK_UPSERT = _upsert(
    table = "market.daily_stock", columns = DAILY_STOCK_COLUMNS,
    key = ("stock_code", "trade_date"),
)

# 증분 시작점 — 마지막으로 적재된 거래일 (비어 있으면 NULL)
DAILY_STOCK_MAX_DATE = "SELECT max(trade_date) FROM market.daily_stock"

# 적재 결과 확인용 요약
DAILY_STOCK_COUNTS = """
SELECT count(*),
       count(DISTINCT stock_code),
       count(DISTINCT trade_date),
       min(trade_date),
       max(trade_date)
  FROM market.daily_stock
"""

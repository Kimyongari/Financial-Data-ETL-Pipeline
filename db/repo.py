"""테이블별 적재·조회 함수 — DAG 는 SQL 을 직접 쓰지 않고 이 함수들만 부른다.

Airflow 에 의존하지 않는다. 접속은 connection.connect(), SQL 문장은 sql.py.
"""
from __future__ import annotations

import logging
from collections.abc import Iterator

from psycopg2.extras import execute_values

from . import sql
from .connection import connect, query, stream

log = logging.getLogger(__name__)


def _upsert(statement: str, rows: list[tuple], page_size: int = 200) -> dict:
    """배치 UPSERT 공통 처리. {"inserted": n, "updated": m} 을 돌려준다."""
    if not rows:
        return {"inserted": 0, "updated": 0}

    with connect() as conn, conn.cursor() as cur:
        results = execute_values(
            cur = cur, sql = statement, argslist = rows,
            page_size = page_size, fetch = True,
        )

    inserted = sum(1 for (is_new,) in results if is_new)
    return {"inserted": inserted, "updated": len(results) - inserted}


# ─────────────────────────────────────────────────────────────────────────────
#  dart.company
# ─────────────────────────────────────────────────────────────────────────────

def upsert_companies(rows: list[tuple]) -> dict:
    """company.json 정규화 튜플(dart.normalize.COLUMNS 순서)을 배치 UPSERT."""
    return _upsert(statement = sql.COMPANY_UPSERT, rows = rows)


def company_codes() -> list[tuple[str, str]]:
    """보고서 수집 대상 — (corp_code, corp_name) 목록."""
    return query(sql = sql.COMPANY_CODES)


def listed_corp_codes() -> list[str]:
    """corp_list 에서 현존 상장사 corp_code — company.json 수집 대상."""
    return [c for (c,) in query(sql = sql.CORP_LIST_LISTED)]


def company_counts() -> dict:
    """적재 결과 확인용 요약."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.COMPANY_COUNTS)
        total, with_stock, currently_listed, ever_updated, last = cur.fetchone()
    return {
        "total": total,
        "with_stock_code": with_stock,
        "currently_listed": currently_listed,
        "ever_updated": ever_updated,
        "last_updated_at": last.isoformat() if last else None,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  dart.report_meta
# ─────────────────────────────────────────────────────────────────────────────

def upsert_reports_meta(rows: list[tuple]) -> dict:
    """list.json 필드 튜플(sql.REPORT_META_COLUMNS 순서)을 배치 UPSERT.

    doc_status/fin_status 등 상태 컬럼은 건드리지 않는다 — 신규 행은
    DEFAULT 'pending' 으로 들어가고, 기존 행의 진행 상태는 보존된다.
    """
    return _upsert(statement = sql.REPORT_META_UPSERT, rows = rows)


def rcept_nos() -> list[str]:
    """메타가 적재된 접수번호 목록. (중복 수집 대상 계산용)"""
    return [no for (no,) in query(sql = sql.REPORT_META_RCEPT_NOS)]


def pending_doc_metas(corp_codes: list[str]) -> list[dict]:
    """주어진 회사들에서 원문을 아직 안 받은 보고서 목록.

    doc_status='pending' 만 고른다 — 'failed'/'not_available' 은 남겨서
    구분해야 재시도 대상을 알 수 있다. dart.datas.get_report() 에 그대로
    넘길 수 있는 키(rcept_no/rcept_dt/report_nm)로 돌려준다.
    """
    rows = query(sql = sql.REPORT_META_PENDING_DOCS, params = (corp_codes,))
    return [
        {"rcept_no": no, "rcept_dt": dt_, "report_nm": nm}
        for no, dt_, nm in rows
    ]


def mark_doc_status(updates: list[tuple[str, str | None, str]]) -> int:
    """원문 수집 결과 기록 — (status, err, rcept_no) 튜플 목록을 일괄 UPDATE."""
    if not updates:
        return 0
    with connect() as conn, conn.cursor() as cur:
        cur.executemany(sql.REPORT_DOC_STATUS_UPDATE, updates)
        return cur.rowcount


def report_counts() -> dict:
    """보고서 적재 결과 확인용 요약 — 원문·재무 수집 상태를 한 번에."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.REPORT_COUNTS)
        (meta, amended, corps, d_done, d_pend, d_na, d_fail,
         f_done, f_pend, f_na, f_fail, origin) = cur.fetchone()
    return {"meta": meta, "amended": amended, "corps": corps,
            "doc_done": d_done, "doc_pending": d_pend,
            "doc_not_available": d_na, "doc_failed": d_fail,
            "fin_done": f_done, "fin_pending": f_pend,
            "fin_not_available": f_na, "fin_failed": f_fail,
            "origin": origin}


# ─────────────────────────────────────────────────────────────────────────────
#  dart.report_origin
# ─────────────────────────────────────────────────────────────────────────────

def corps_with_pending_docs() -> list[str]:
    """원문을 아직 안 받은 보고서가 있는 회사 목록."""
    return [c for (c,) in query(sql = sql.CORPS_WITH_PENDING_DOCS)]


def upsert_reports_origin(rows: list[tuple]) -> dict:
    """원문 튜플(sql.REPORT_ORIGIN_COLUMNS 순서 — get_ori_file 의 키와 같다)을
    배치 UPSERT. 원문은 행당 수 MB 라 page_size 를 작게 잡는다."""
    return _upsert(statement = sql.REPORT_ORIGIN_UPSERT, rows = rows, page_size = 20)


def origin_rcept_nos() -> list[str]:
    """원문이 적재된 접수번호 목록."""
    return [no for (no,) in query(sql = sql.REPORT_ORIGIN_RCEPT_NOS)]


def iter_report_origins(batch: int = 20) -> Iterator[dict]:
    """원문 전체를 dict 로 하나씩 순회한다.

    file_cts 가 행당 수 MB 라 query() 로 받으면 메모리가 터진다 —
    서버 사이드 커서(stream)로 batch 행씩만 받아온다.
    """
    yield from stream(sql.REPORT_ORIGIN_ALL, batch = batch, as_dict = True)


# ─────────────────────────────────────────────────────────────────────────────
#  dart.corp_list
# ─────────────────────────────────────────────────────────────────────────────

def sync_corp_list(rows: list[tuple]) -> dict:
    """corpCode.xml 전문 스냅샷(CORP_LIST_COLUMNS 순서)과 diff 동기화.

    변화 없는 행은 건드리지 않는다 — 신규 INSERT, 변경·재등장만 UPDATE,
    이번 전문에 없는 법인은 deleted_at 마킹. 전 과정이 한 트랜잭션이라
    중간에 죽으면 통째로 롤백된다.

    안전장치: 전문이 비었거나(파싱 실패 의심) 삭제 마킹이 활성 행의 1% 를
    넘으면(잘린 스냅샷 의심 — corpCode.xml 파서가 recover=True 라 손상된
    XML 도 '부분 성공'할 수 있다) 예외를 던져 롤백한다. 정상 일일 변동은
    수십 건 수준이다.
    """
    if not rows:
        raise ValueError("corp_list 스냅샷이 비어 있다 — 전체 삭제 마킹을 방지하기 위해 중단")

    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.CORP_LIST_STAGING_DDL)
        execute_values(cur = cur, sql = sql.CORP_LIST_STAGING_INSERT,
                       argslist = rows, page_size = 5000)

        cur.execute(sql.CORP_LIST_MERGE)
        results = cur.fetchall()
        inserted = sum(1 for (is_new,) in results if is_new)
        updated = len(results) - inserted

        cur.execute(sql.CORP_LIST_MARK_DELETED)
        deleted = cur.rowcount

        cur.execute("SELECT count(*) FROM dart.corp_list WHERE deleted_at IS NULL")
        (active,) = cur.fetchone()
        if active > 10_000 and deleted > active * 0.01:
            raise RuntimeError(
                f"삭제 마킹이 {deleted}건으로 활성 {active}건의 1% 를 넘는다 — "
                "잘린 스냅샷으로 의심되어 롤백한다"
            )

    return {"snapshot": len(rows), "inserted": inserted,
            "updated": updated, "deleted": deleted}


def corp_list_counts() -> dict:
    """동기화 결과 확인용 요약."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.CORP_LIST_COUNTS)
        total, active, listed, deleted = cur.fetchone()
    return {"total": total, "active": active, "listed": listed, "deleted": deleted}


# ─────────────────────────────────────────────────────────────────────────────
#  dart.fin_stmt
# ─────────────────────────────────────────────────────────────────────────────

def upsert_fin_stmts(rows: list[tuple]) -> dict:
    """재무제표 계정 튜플(dart.normalize.FIN_STMT_COLUMNS 순서)을 배치 UPSERT.

    행이 좁아(원문 같은 TOAST 없음) page_size 를 크게 잡아도 된다.

    안전망: 같은 배치 안에 PK 9컬럼이 같은 행이 있으면 마지막 것만 남긴다 —
    같은 키가 한 INSERT 문에 두 번 들어가면 ON CONFLICT 가
    CardinalityViolation 으로 배치 전체를 죽인다. 정상 데이터에선 안 생기지만
    (9키 실측 중복 0), API 가 어긋난 행을 줄 때 배치가 통째로 죽는 것을 막는다.
    """
    deduped = {row[:8] + (row[20],): row for row in rows}
    if len(deduped) < len(rows):
        log.warning("fin_stmt 배치 안 9키 중복 %d행 — 마지막 값만 남김",
                    len(rows) - len(deduped))
        rows = list(deduped.values())
    return _upsert(statement = sql.FIN_STMT_UPSERT, rows = rows, page_size = 500)


def pending_fin_metas(corp_codes: list[str]) -> dict[str, list[dict]]:
    """주어진 회사들에서 재무제표를 아직 안 받은 보고서 — 회사별로 묶어서.

    fin_status='pending' 만 고른다. 반환된 rcept_dt 의 연도로 호출 조합을
    좁히고, 수집이 끝나면 mark_fin_status 로 상태를 기록한다.
    """
    rows = query(sql = sql.REPORT_META_PENDING_FINS, params = (corp_codes,))
    out: dict[str, list[dict]] = {}
    for corp_code, corp_name, rcept_no, rcept_dt in rows:
        out.setdefault(corp_code, []).append(
            {"corp_name": corp_name, "rcept_no": rcept_no, "rcept_dt": rcept_dt})
    return out


def corps_with_pending_fins() -> list[str]:
    """재무제표를 아직 안 받은 보고서가 있는 회사 목록."""
    return [c for (c,) in query(sql = sql.CORPS_WITH_PENDING_FINS)]


def backfill_meta_report_keys(corp_codes: list[str]) -> int:
    """fin_stmt 에서 report_meta 의 reprt_code/bsns_year 를 역채움.

    재무 응답 행에 rcept_no·reprt_code·bsns_year 가 함께 오므로 추가 콜 없이
    채울 수 있다. 이미 같은 값이면 건드리지 않는다 (dead tuple 방지).
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.META_KEYS_BACKFILL, (corp_codes,))
        return cur.rowcount


def mark_fin_status(updates: list[tuple[str, str | None, str]]) -> int:
    """재무 수집 결과 기록 — (status, err, rcept_no) 튜플 목록을 일괄 UPDATE."""
    if not updates:
        return 0
    with connect() as conn, conn.cursor() as cur:
        cur.executemany(sql.REPORT_FIN_STATUS_UPDATE, updates)
        return cur.rowcount


def fin_stmt_counts() -> dict:
    """재무 적재 결과 확인용 요약."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql.FIN_STMT_COUNTS)
        rows, corps, pending, done, na, failed = cur.fetchone()
    return {"rows": rows, "corps": corps, "fin_pending": pending,
            "fin_done": done, "fin_not_available": na, "fin_failed": failed}






































# ─────────────────────────────────────────────────────────────────────────────
#  market.daily_stock
# ─────────────────────────────────────────────────────────────────────────────

def upsert_daily_stocks(rows: list[tuple]) -> dict:
    """market/client.py COLUMNS 순서 튜플을 배치 UPSERT."""
    return _upsert(statement = sql.DAILY_STOCK_UPSERT, rows = rows, page_size = 1000)


def daily_stock_max_date():
    """마지막 적재 거래일 (date | None) — 증분 수집의 시작점."""
    return query(sql = sql.DAILY_STOCK_MAX_DATE)[0][0]


def daily_stock_counts() -> dict:
    rows, corps, days, first, last = query(sql = sql.DAILY_STOCK_COUNTS)[0]
    return {"rows": rows, "stocks": corps, "days": days,
            "first_date": str(first), "last_date": str(last)}

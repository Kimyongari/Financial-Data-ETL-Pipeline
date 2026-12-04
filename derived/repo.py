"""derived 계층 적재 함수 — DAG 는 SQL 을 직접 쓰지 않고 이 함수들만 부른다."""
from __future__ import annotations

import logging

from db.connection import connect, query

from . import sql

log = logging.getLogger(__name__)


def _run(statement: str, params = None) -> int:
    """UPDATE/INSERT 한 문장 실행, 영향 행 수 반환."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(statement, params)
        return cur.rowcount


# ── calc_metrics — 태스크당 함수 하나 ──────────────────────────────────────────

def seed() -> int:
    return _run(sql.SEED)

def fill_income() -> int:
    return _run(sql.FILL_INCOME)

def fill_capex() -> int:
    return _run(sql.FILL_CAPEX)

def fill_netdebt() -> int:
    return _run(sql.FILL_NETDEBT)

def fill_nci() -> int:
    return _run(sql.FILL_NCI)

def fill_da_fca() -> int:
    return _run(sql.FILL_DA_FCA)

def fill_da_llm() -> int:
    """게이트를 잃은 llm 값을 먼저 빼고, 통과분을 채운다. 반환은 채운 행 수."""
    lost = _run(sql.CLEAR_DA_LLM_LOST)
    if lost:
        log.info("게이트 통과가 취소된 llm 값 %s행을 비움 (diff·approx 가 다시 채운다)", f"{lost:,}")
    return _run(sql.FILL_DA_LLM)

def fill_da_diff() -> int:
    """같은 해 fca 누적 앵커로 빈 슬롯을 차감·비례 산출한다 (da_source='diff')."""
    return _run(sql.FILL_DA_DIFF)

def fill_da_approx() -> dict:
    same = _run(sql.FILL_DA_APPROX_SAME_YEAR)
    prev = _run(sql.FILL_DA_APPROX_PREV_YEAR)   # 당해년 등 연간이 아직 없는 분기
    return {"same_year": same, "prev_year": prev}

def fill_ebitda() -> int:
    return _run(sql.FILL_EBITDA)

def coverage() -> list[tuple]:
    return query(sql = sql.COVERAGE)

def calc_summary() -> dict:
    """calc_metrics 전체 규모와 파생 컬럼별 채움 행수."""
    (rows, corps, y_min, y_max, revenue, ebit_op, capex,
     net_debt_incl, da, ebitda_op, nci) = query(sql = sql.CALC_SUMMARY)[0]
    return {"rows": rows, "corps": corps, "years": f"{y_min}~{y_max}",
            "revenue": revenue, "ebit_op": ebit_op, "capex": capex,
            "net_debt_incl": net_debt_incl, "da": da,
            "ebitda_op": ebitda_op, "nci": nci}

def llm_funnel() -> dict:
    """llm_da 깔때기 — 대상 → 파싱 결과 → 게이트 판정."""
    (total, done, no_table, failed, pending,
     passed, rejected, undecided) = query(sql = sql.LLM_FUNNEL)[0]
    return {"total": total, "done": done, "no_table": no_table,
            "failed": failed, "pending": pending,
            "passed": passed, "rejected": rejected, "undecided": undecided}


# ── llm_da ────────────────────────────────────────────────────────────────────

def llm_seed_targets() -> int:
    return _run(sql.LLM_SEED_TARGETS)

def llm_reset_rejected(*, max_attempts: int = 3) -> int:
    """게이트 기각분을 pending 으로 되돌린다 (시도 횟수 상한 미만만)."""
    return _run(sql.LLM_RESET_REJECTED, (max_attempts,))

def llm_pending_rcept_nos() -> list[str]:
    return [no for (no,) in query(sql = sql.LLM_PENDING)]

def llm_still_pending(rcept_nos: list[str]) -> list[str]:
    """배치 중 아직 pending 인 것만 — 재시도 배치의 중복 파싱 방지."""
    return [no for (no,) in query(sql = sql.LLM_STILL_PENDING, params = (rcept_nos,))]

def llm_pending_rows(rcept_no: str) -> list[tuple[str, int]]:
    """원문 하나에서 아직 안 읽은 기준들 — [(fs_div, 그 보고서의 기준 수)]."""
    return query(sql = sql.LLM_PENDING_ROWS, params = (rcept_no,))

def llm_save(rcept_no: str, fs_div: str, *, da_ppe = None, da_intang = None, da_rou = None,
             da_invprop = None, unit = None, src_titles = None,
             status: str = "done", err: str | None = None, model: str | None = None) -> None:
    _run(sql.LLM_SAVE, (da_ppe, da_intang, da_rou, da_invprop,
                        unit, src_titles, status, err, model, rcept_no, fs_div))

def llm_gate() -> dict:
    """게이트 실행 — 실행 순서가 곧 우선순위다. 비교는 전부 같은 기준끼리.

    연간을 먼저 판정해야(①→③) 분기가 그 연간을 기준으로 쓸 수 있다(②).
    기준 연간이 끝내 없는 분기만 분기말 자산 규모로 판정한다(④).
    연간이 나중에 통과하거나 취소되면 이미 판정된 분기도 다시 판정한다(③-1).
    밴드는 실측 기반 초기값 — 기각률을 보고 조정한다:
        asset_scale 0.01~1.2  (단위 오인 ×10·×194 차단이 목적, 관대하게)
        timeseries  0.4~2.5   (인접 연도 fca 대비)
        quarter     0.8~1.25  (정답 40건 실측에서 오류가 전부 이 밖이었다)
    """
    return {
        "all_null_rejected": _run(sql.GATE_ALL_NULL),
        "annual_scale": _run(sql.GATE_ANNUAL_SCALE, (0.01, 1.2)),
        "annual_timeseries_rejected": _run(sql.GATE_ANNUAL_TIMESERIES, (0.4, 2.5)),
        # 연간 판정이 끝난 뒤, 분기 판정 전에 — 기준 연간이 바뀐 분기를 다시 판정 대상으로
        "quarters_reopened": _run(sql.GATE_REOPEN_QUARTERS),
        "quarter_vs_fca": _run(sql.GATE_QUARTER_VS_FCA, (0.8, 1.25)),
        "quarter_vs_llm": _run(sql.GATE_QUARTER_VS_LLM, (0.8, 1.25)),
        "quarter_scale": _run(sql.GATE_QUARTER_SCALE, (0.01, 1.2)),
    }

def llm_status() -> list[tuple]:
    return query(sql = sql.LLM_STATUS)

def origin_text(rcept_no: str) -> str | None:
    """원문 1건의 텍스트. 행이 수 MB 라 건별로만 읽는다."""
    rows = query(sql = "SELECT file_cts FROM dart.report_origin WHERE rcept_no = %s",
                 params = (rcept_no,))
    return rows[0][0] if rows else None

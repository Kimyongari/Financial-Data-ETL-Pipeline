"""분기 재판정 — 기준 연간이 나중에 생기거나 사라진 분기를 다시 판정하고,
게이트를 잃은 llm 값을 calc_metrics 에서 빼는 규칙.

앞쪽은 실행 순서만 보는 단위 테스트다. 뒤쪽(integration)은 실제 Postgres 에 가짜 회사
행을 넣고 게이트 SQL 을 돌린 뒤 롤백한다 — 테이블 내용은 바뀌지 않는다.

    uv run --env-file .env pytest -m integration tests/test_gate_reopen.py
"""
from __future__ import annotations

import pytest
from derived import repo, sql


def _record(monkeypatch) -> list[str]:
    calls: list[str] = []

    def fake_run(statement, params = None):
        calls.append(next(k for k, v in vars(sql).items() if v is statement))
        return 0

    monkeypatch.setattr(repo, "_run", fake_run)
    return calls


def test_분기_재판정은_연간_판정_뒤_분기_판정_앞에_돈다(monkeypatch):
    calls = _record(monkeypatch)
    out = repo.llm_gate()
    i = calls.index("GATE_REOPEN_QUARTERS")
    assert calls.index("GATE_ANNUAL_SCALE") < i and calls.index("GATE_ANNUAL_TIMESERIES") < i
    assert i < calls.index("GATE_QUARTER_VS_FCA") < calls.index("GATE_QUARTER_VS_LLM")
    assert i < calls.index("GATE_QUARTER_SCALE")
    assert "quarters_reopened" in out


def test_llm_채우기_전에_통과가_취소된_값을_뺀다(monkeypatch):
    calls = _record(monkeypatch)
    repo.fill_da_llm()
    assert calls == ["CLEAR_DA_LLM_LOST", "FILL_DA_LLM"]


# ── 실제 DB ────────────────────────────────────────────────────────────────────

CORP = "99999999"   # 가짜 회사 — 연도도 2099 라 실제 행과 겹치지 않는다
YEAR = 2099


@pytest.fixture
def cur():
    import db
    try:
        db.ping()
    except Exception as e:
        pytest.skip(f"Postgres 에 붙을 수 없다 ({db.masked_dsn()}): {e}")
    import psycopg2
    from db.connection import dsn
    conn = psycopg2.connect(dsn())
    try:
        with conn.cursor() as c:
            yield c
    finally:
        conn.rollback()     # 넣은 가짜 행과 UPDATE 를 모두 되돌린다
        conn.close()


def _llm(cur, reprt: str, val: int, gate_passed, gate_basis, fs: str = "CFS"):
    cur.execute("""
        INSERT INTO derived.llm_da (rcept_no, corp_code, bsns_year, reprt_code, fs_div,
                                    da_ppe, unit, parse_status, gate_passed, gate_basis)
        VALUES (%s, %s, %s, %s, %s, %s, '원', 'done', %s, %s)""",
        (f"T{YEAR}{reprt}{fs}", CORP, YEAR, reprt, fs, val, gate_passed, gate_basis))


def _gate(cur, rcept_suffix: str, fs: str = "CFS"):
    cur.execute("SELECT gate_passed, gate_basis FROM derived.llm_da WHERE rcept_no = %s AND fs_div = %s",
                (f"T{YEAR}{rcept_suffix}{fs}", fs))
    return cur.fetchone()


@pytest.mark.integration
def test_연간이_생기면_분기_규모_판정을_연간_대비로_다시_본다(cur):
    _llm(cur, "11011", 400, True, "asset_scale")          # 연간 400
    _llm(cur, "11012", 200, True, "quarter_scale")        # 반기 200 = 400 × 2/4 → 맞음
    _llm(cur, "11013", 900, True, "quarter_scale")        # 1분기 900 ≫ 400 × 1/4 → 어긋남
    cur.execute(sql.GATE_REOPEN_QUARTERS)
    assert _gate(cur, "11012") == (None, None) and _gate(cur, "11013") == (None, None)
    cur.execute(sql.GATE_QUARTER_VS_LLM, (0.8, 1.25))
    assert _gate(cur, "11012") == (True, "annual_llm")
    assert _gate(cur, "11013") == (False, "annual_llm")
    cur.execute(sql.GATE_REOPEN_QUARTERS)                 # 한 번 판정되면 다시 열리지 않는다
    assert _gate(cur, "11012") == (True, "annual_llm")


@pytest.mark.integration
def test_기준_연간이_취소되면_연간_대비_판정을_다시_연다(cur):
    _llm(cur, "11011", 400, False, "timeseries")
    _llm(cur, "11012", 200, True, "annual_llm")
    cur.execute(sql.GATE_REOPEN_QUARTERS)
    assert _gate(cur, "11012") == (None, None)


@pytest.mark.integration
def test_다른_기준_연간은_보지_않는다(cur):
    _llm(cur, "11011", 400, True, "asset_scale", fs = "OFS")
    _llm(cur, "11012", 200, True, "quarter_scale", fs = "CFS")
    cur.execute(sql.GATE_REOPEN_QUARTERS)
    assert _gate(cur, "11012", fs = "CFS") == (True, "quarter_scale")


@pytest.mark.integration
def test_통과가_취소된_llm_값은_calc_metrics_에서_빠진다(cur):
    cur.execute("""
        INSERT INTO derived.calc_metrics (corp_code, bsns_year, reprt_code, fs_div, da, da_source, ebit_op, ebitda_op)
        VALUES (%s, %s, '11013', 'CFS', 900, 'llm', 100, 1000),
               (%s, %s, '11012', 'CFS', 200, 'llm', 100, 300)""", (CORP, YEAR, CORP, YEAR))
    _llm(cur, "11013", 900, False, "annual_llm")
    _llm(cur, "11012", 200, True, "annual_llm")
    cur.execute(sql.CLEAR_DA_LLM_LOST)
    cur.execute("""SELECT reprt_code, da, da_source, ebitda_op FROM derived.calc_metrics
                    WHERE corp_code = %s AND bsns_year = %s ORDER BY reprt_code""", (CORP, YEAR))
    assert cur.fetchall() == [("11012", 200, "llm", 300), ("11013", None, None, None)]

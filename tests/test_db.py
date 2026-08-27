"""db 헬퍼 통합 테스트 — 실제 Postgres 가 필요하다.

기본 실행에서는 제외된다 (pyproject 의 `integration` 마커).

    uv run --env-file .env pytest -m integration
    uv run --env-file .env pytest -m integration -v

스택이 떠 있어야 한다:  docker compose ps
"""
from __future__ import annotations

import db
import pytest

pytestmark = pytest.mark.integration


@pytest.fixture(scope = "module", autouse = True)
def _require_db():
    try:
        db.ping()
    except Exception as e:
        pytest.skip(f"Postgres 에 붙을 수 없다 ({db.masked_dsn()}): {e}")


class TestQuery:
    def test_scalar(self):
        assert db.scalar("SELECT 1") == 1

    def test_파라미터_바인딩(self):
        # 문자열 포매팅이 아니라 %s 로 넘긴다 (SQL 인젝션 방지)
        rows = db.query("SELECT %s::int + %s::int", params = (2, 3))
        assert rows == [(5,)]

    def test_query_는_튜플_리스트(self):
        rows = db.query("SELECT corp_code, corp_name FROM dart.company LIMIT 5")
        assert len(rows) == 5
        assert all(isinstance(r, tuple) and len(r) == 2 for r in rows)

    def test_query_dicts_는_컬럼명으로_접근(self):
        rows = db.query_dicts("SELECT corp_code, corp_name FROM dart.company LIMIT 3")
        assert len(rows) == 3
        assert set(rows[0]) == {"corp_code", "corp_name"}


class TestStream:
    def test_전체_행수가_query_와_같다(self):
        sql = "SELECT corp_code FROM dart.company"
        assert sum(1 for _ in db.stream(sql)) == len(db.query(sql))

    def test_제너레이터다(self):
        import types
        g = db.stream("SELECT corp_code FROM dart.company")
        assert isinstance(g, types.GeneratorType)
        g.close()

    def test_batch_보다_작은_결과(self):
        rows = list(db.stream("SELECT corp_code FROM dart.company LIMIT 7", batch = 1000))
        assert len(rows) == 7

    def test_batch_보다_큰_결과(self):
        """batch 를 잘게 쪼개도 전체가 온다 — FETCH 가 여러 번 도는 경로."""
        rows = list(db.stream("SELECT corp_code FROM dart.company", batch = 10))
        assert len(rows) == db.scalar("SELECT count(*) FROM dart.company")

    def test_as_dict(self):
        row = next(db.stream(
            "SELECT corp_code, corp_name FROM dart.company LIMIT 1", as_dict = True))
        assert isinstance(row, dict)
        assert set(row) == {"corp_code", "corp_name"}

    def test_중간에_break_해도_커넥션이_남지_않는다(self):
        before = db.scalar(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        for _ in range(5):
            for i, _row in enumerate(db.stream("SELECT i FROM generate_series(1, 100000) i")):
                if i >= 10:
                    break          # 제너레이터가 닫히며 커넥션도 닫혀야 한다
        after = db.scalar(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
        assert after <= before + 1, f"커넥션 누수 의심: {before} → {after}"

    def test_파라미터_바인딩(self):
        rows = list(db.stream(
            "SELECT corp_code FROM dart.company WHERE corp_cls = %s", params = ("Y",)))
        expected = db.scalar("SELECT count(*) FROM dart.company WHERE corp_cls = 'Y'")
        assert len(rows) == expected


class TestStreamBatches:
    def test_묶음_크기와_전체_보존(self):
        total = db.scalar("SELECT count(*) FROM dart.company")
        chunks = list(db.stream_batches("SELECT corp_code FROM dart.company", batch = 500))
        assert sum(len(c) for c in chunks) == total
        assert all(len(c) <= 500 for c in chunks)
        assert all(len(c) == 500 for c in chunks[:-1]), "마지막 묶음 외에는 꽉 차야 한다"

    def test_빈_결과는_묶음도_없다(self):
        chunks = list(db.stream_batches(
            "SELECT corp_code FROM dart.company WHERE corp_code = '00000000'"))
        assert chunks == []

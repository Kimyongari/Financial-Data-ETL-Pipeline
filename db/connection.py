"""DB 접속 — Airflow 에 의존하지 않는다.

이 패키지는 Airflow 없이도 돌아야 한다. 로컬에서 `uv run` 으로 같은 코드를
테스트하려면 Airflow 의 `PostgresHook` 을 쓸 수 없다(설치가 무겁고, 컨테이너
밖에서는 메타DB 도 없다).

그래서 접속 정보를 환경변수에서 읽는다. `.env` 하나가 단일 출처가 되고,
컨테이너와 로컬의 차이는 **호스트 이름 하나**뿐이다.

    로컬        DART_PG_HOST=localhost        (.env)
    컨테이너    DART_PG_HOST=dart-postgres    (compose 의 environment 가 덮어씀)

Airflow Connection `dart_pg` 는 그대로 남아 있다 — SQL 오퍼레이터를 쓰거나
UI 에서 쿼리를 돌릴 때 필요하다. 파이썬 코드 경로에서는 이 모듈을 쓴다.
"""
from __future__ import annotations

import contextlib
import itertools
import logging
import os
from collections.abc import Iterator

import psycopg2
import psycopg2.extensions
from psycopg2.extras import RealDictCursor

log = logging.getLogger(__name__)

# 서버 사이드 커서 이름은 트랜잭션 안에서 유일해야 한다.
_cursor_seq = itertools.count()


def dsn() -> str:
    """환경변수로 libpq 접속 문자열을 만든다.

    `DART_PG_DSN` 이 있으면 그것을 그대로 쓴다 (운영에서 통째로 주입할 때).
    """
    direct = os.environ.get("DART_PG_DSN")
    if direct:
        return direct

    host = os.environ.get("DART_PG_HOST", "localhost")
    port = os.environ.get("DART_PG_PORT", "5432")
    db = os.environ.get("DART_PG_DB", "dartdb")
    user = os.environ.get("DART_PG_USER", "dart")
    pw = os.environ.get("DART_PG_PASSWORD")

    if not pw:
        raise RuntimeError(
            "DART_PG_PASSWORD 가 없다. 로컬에서는 `uv run --env-file .env ...` 로 "
            "실행하거나 dotenv 로 .env 를 읽어야 한다."
        )
    return f"host={host} port={port} dbname={db} user={user} password={pw}"


def masked_dsn() -> str:
    """로그에 남겨도 되는 형태."""
    host = os.environ.get("DART_PG_HOST", "localhost")
    port = os.environ.get("DART_PG_PORT", "5432")
    db = os.environ.get("DART_PG_DB", "dartdb")
    user = os.environ.get("DART_PG_USER", "dart")
    return f"{user}@{host}:{port}/{db}"


@contextlib.contextmanager
def connect():
    """커넥션 컨텍스트. 정상 종료 시 commit, 예외 시 rollback, 항상 close.

    psycopg2 의 `with conn:` 은 트랜잭션만 닫고 커넥션은 열어둔다.
    그래서 close 를 직접 해야 한다.
    """
    conn = psycopg2.connect(dsn = dsn())
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query(sql: str, params = None) -> list[tuple]:
    """결과 전체를 리스트로 받는다. **작은 결과에만 쓴다.**

    psycopg2 의 기본 커서는 클라이언트 사이드다 — `execute()` 가 끝난 순간
    이미 모든 행이 파이썬 메모리에 있다. `fetchone()` 을 돌려도 전송은 이미 끝났다.
    수천 행·짧은 컬럼이면 문제없지만, 원문 XML 처럼 행이 크면 `stream()` 을 써야 한다.
    """
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def query_dicts(sql: str, params = None) -> list[dict]:
    """`query()` 의 dict 버전. 컬럼명으로 꺼내 쓸 때."""
    with connect() as conn, conn.cursor(cursor_factory = RealDictCursor) as cur:
        cur.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]


def scalar(sql: str, params = None):
    """단일 값. `SELECT count(*) ...` 같은 것."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
        return row[0] if row else None


def stream(sql: str, params = None, *, batch: int = 1000, as_dict: bool = False) -> Iterator:
    """행을 **하나씩 yield** 한다 — 전체를 메모리에 담지 않는다.

    `conn.cursor(name = ...)` 로 **서버 사이드 커서**를 만든다. psycopg2 가 내부에서
    `DECLARE` / `FETCH` 로 바꿔주므로, 서버가 결과를 들고 있고 클라이언트는
    `batch` 행씩만 받아온다.

    Parameters
    ----------
    batch
        한 번의 네트워크 왕복으로 받아올 행 수 (`itersize`). 기본 1000.
        행이 큰 테이블(원문 XML 등)은 10~50 으로 줄인다 — 1000 이면
        1.7MB × 1000 = 1.7GB 를 한 번에 받는다.
    as_dict
        True 면 dict, False 면 tuple 을 yield.

    주의
    ----
    * 서버 사이드 커서는 **트랜잭션 안에서만** 산다. 그래서 이 함수는
      제너레이터를 다 소비하거나 닫을 때까지 커넥션을 열어 둔다.
      루프 안에서 오래 걸리는 작업을 하면 그만큼 트랜잭션이 길어진다.
    * 도중에 `break` 해도 안전하다 — 제너레이터가 닫히면서 커넥션도 닫힌다.
    * 같은 커넥션으로 다른 쿼리를 동시에 날리지 말 것. 필요하면 결과를
      먼저 리스트로 받거나 커넥션을 따로 연다.

    Examples
    --------
    >>> for corp_code, corp_name in stream("SELECT corp_code, corp_name FROM dart.company"):
    ...     ...
    >>> for row in stream("SELECT * FROM dart.company WHERE corp_cls = %s",
    ...                   params = ("Y",), as_dict = True):
    ...     print(row["corp_name"])
    """
    name = f"dart_stream_{os.getpid()}_{next(_cursor_seq)}"
    factory = RealDictCursor if as_dict else None

    with (
        connect() as conn,
        conn.cursor(name = name, cursor_factory = factory) as cur,
    ):
        cur.itersize = batch
        cur.execute(sql, params)
        for row in cur:
            yield dict(row) if as_dict else row


def stream_batches(sql: str, params = None, *, batch: int = 1000) -> Iterator[list[tuple]]:
    """`stream()` 과 같은데 `batch` 개씩 묶어서 yield 한다.

    UPSERT 처럼 배치 단위로 처리할 때 쓴다 — 행마다 INSERT 를 날리는 것보다
    `execute_values` 로 묶어 보내는 게 훨씬 빠르다.
    """
    chunk: list[tuple] = []
    for row in stream(sql, params, batch = batch):
        chunk.append(row)
        if len(chunk) >= batch:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


def ping() -> dict:
    """접속 확인용. 로컬 세팅이 됐는지 볼 때 쓴다."""
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT version(), current_database(), current_user")
        version, db, user = cur.fetchone()
        cur.execute("""
            SELECT count(*) FROM information_schema.tables
             WHERE table_schema = 'dart'
        """)
        (tables,) = cur.fetchone()
    return {
        "target": masked_dsn(),
        "server": version.split(sep = ",")[0],
        "database": db,
        "user": user,
        "dart_tables": tables,
    }

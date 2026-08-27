"""DB 계층 — 접속·조회·적재. DAG 에서 쓰는 SQL 은 전부 여기에 있다.

    connection.py   접속과 실행 헬퍼 (connect / query / stream / ping …)
    sql.py          모든 SQL 문장 — DAG·스크립트에 SQL 을 직접 쓰지 않는다
    repo.py         테이블별 적재·조회 함수 (DAG 는 이 함수들만 부른다)
    init/           컨테이너 최초 기동 시 실행되는 스키마 (01_schema.sql)

의존 규칙: db 는 dart 를 import 할 수 있다(적재 컬럼 순서 COLUMNS 등).
반대로 dart 는 db 를 절대 import 하지 않는다.

스키마 정의는 db/init/01_schema.sql, 설명은 docs/schemas.md 를 본다.
"""
from . import repo, sql
from .connection import (
    connect,
    masked_dsn,
    ping,
    query,
    query_dicts,
    scalar,
    stream,
    stream_batches,
)

__all__ = [
    "connect", "masked_dsn", "ping", "query", "query_dicts", "scalar",
    "stream", "stream_batches", "repo", "sql",
]

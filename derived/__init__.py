"""파생 계층 — dart 원본에서 지표를 계산·파싱해 derived 스키마에 쌓는다.

    sql.py       calc_metrics 를 채우는 단계별 SQL (컬럼 그룹당 한 문장)
    repo.py      위 SQL 을 실행하는 함수들 (DAG 는 이 함수만 부른다)
    extract.py   공시 원문에서 자산 변동표 주석 구간만 잘라내기
    llm.py       LLM 호출 (OpenAI 호환 엔드포인트, 환경변수 설정)

의존 규칙: derived 는 db 를 import 한다 (접속·조회). dart 는 import 하지 않는다
(API 를 부를 일이 없다 — 입력은 전부 이미 적재된 테이블이다).
감가상각 채움 방식: docs/da-pipeline.md
"""
from . import extract, llm, repo, sql

__all__ = ["extract", "llm", "repo", "sql"]

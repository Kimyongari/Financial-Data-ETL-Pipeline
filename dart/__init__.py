"""OpenDART 접근 계층 — 클라이언트와 API 조회 코드만 있다.

    client.py      DartClient (인증키 로테이션, status 분기), make_client()
    config.py      설정 해석 (Airflow Variable → 환경변수 → 기본값)
    datas.py       엔드포인트별 조회·파싱 (corpCode.xml, list.json, document.xml)
    normalize.py   API 응답 → 적재 가능한 값으로 정규화

의존 규칙: 이 패키지는 **어디에도 의존하지 않는다** — Airflow 도, db 패키지도
import 하지 않는다. 그래서 어떤 스크립트에서든 단독으로 가져다 쓸 수 있다.
(db 가 dart 를 import 하는 것은 허용, 그 반대는 금지)
"""
from . import config, datas, normalize
from .client import (
    NO_DATA,
    NO_FILE,
    OK,
    AllKeysExhausted,
    DartClient,
    DartError,
    DocumentNotAvailable,
    make_client,
)

__all__ = [
    "NO_DATA", "NO_FILE", "OK", "AllKeysExhausted", "DartClient",
    "DartError", "DocumentNotAvailable",
    "make_client", "config", "datas", "normalize",
]

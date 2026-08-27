"""KRX Open API(openapi.krx.co.kr) 일별매매정보 클라이언트.

시장별 엔드포인트 3개를 쓴다 — 기준일(basDd) 하나를 주면 그 시장 전 종목의
시세(시가·고가·저가·종가·거래량·거래대금·상장주식수·시가총액)가 온다:

    stk_bydd_trd   유가증권(KOSPI)     ksq_bydd_trd   코스닥(KOSDAQ)
    knx_bydd_trd   코넥스(KONEX)

특성 (공공데이터포털 금융위 API 와 다른 점):
  * 인증키를 쿼리가 아니라 **HTTP 헤더 `AUTH_KEY`** 로 보낸다.
  * 인증키 발급과 별개로 **서비스마다 이용신청**이 필요하다 (미신청이면 오류).
  * **전일(T-1)까지만 제공** — 당일 데이터는 다음 날 나온다.
  * 페이지네이션 없음 — 기준일 하나 = 시장당 1콜, 하루 = 3콜.

휴장일·미제공일은 빈 목록으로 온다 — 오류가 아니라 "데이터 없음"이므로
빈 리스트를 돌려준다 (수집 DAG 가 다음 실행에 이어받는다).

인증키: env `KRX_API_KEY`.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

BASE_URL = "https://data-dbg.krx.co.kr/svc/apis/sto"
ENDPOINTS = (            # (엔드포인트, 시장 라벨 — 응답 MKT_NM 이 비면 이걸 쓴다)
    ("stk_bydd_trd", "KOSPI"),
    ("ksq_bydd_trd", "KOSDAQ"),
    ("knx_bydd_trd", "KONEX"),
)
CALL_INTERVAL = 0.3      # 시장·날짜 사이 간격 — 백필 때 서버를 배려
TIMEOUT = 30

# market.daily_stock 적재 튜플의 컬럼 순서 — db/sql.py 의 UPSERT 가 이걸 쓴다
COLUMNS = ("stock_code", "trade_date", "itms_nm", "market",
           "open", "high", "low", "close",
           "volume", "trade_value", "listed_shares", "market_cap")


class MarketApiError(RuntimeError):
    """API 오류 — 키 미설정·미신청·HTTP 실패·응답 형식 이상."""


def _auth_key() -> str:
    key = os.environ.get("KRX_API_KEY", "").strip()
    if not key:
        raise MarketApiError("KRX_API_KEY 가 비어 있다 (.env 확인)")
    return key


def _get(endpoint: str, bas_dd: str) -> list[dict]:
    """엔드포인트 하나 호출 — OutBlock_1 행 목록을 돌려준다."""
    url = f"{BASE_URL}/{endpoint}?basDd={bas_dd}"
    req = urllib.request.Request(url, headers={
        "AUTH_KEY": _auth_key(), "User-Agent": "darts-batch"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        # 미신청 서비스·키 오류가 여기로 온다 — 본문을 그대로 보여주는 게 빠르다
        body = e.read().decode("utf-8", errors="replace")[:300]
        raise MarketApiError(f"{endpoint} HTTP {e.code} — {body}") from e

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise MarketApiError(f"{endpoint} JSON 아님: {raw[:200]}") from e
    if "OutBlock_1" not in data:
        raise MarketApiError(f"{endpoint} 응답에 OutBlock_1 없음: {raw[:200]}")
    return data["OutBlock_1"] or []


def _num(v) -> int | float | None:
    """값은 문자열 — 빈 값·'-' 는 None, 쉼표는 제거."""
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return None
    return float(s) if "." in s else int(s)


def _to_row(item: dict, market_label: str) -> tuple:
    """응답 1건 → COLUMNS 순서의 적재 튜플."""
    return (
        item["ISU_CD"],                       # stock_code (6자리)
        item["BAS_DD"],                       # trade_date (YYYYMMDD → PG date)
        item.get("ISU_NM"),                   # 종목명
        item.get("MKT_NM") or market_label,   # KOSPI / KOSDAQ / KONEX
        _num(item.get("TDD_OPNPRC")),         # 시가
        _num(item.get("TDD_HGPRC")),          # 고가
        _num(item.get("TDD_LWPRC")),          # 저가
        _num(item.get("TDD_CLSPRC")),         # 종가
        _num(item.get("ACC_TRDVOL")),         # 거래량
        _num(item.get("ACC_TRDVAL")),         # 거래대금
        _num(item.get("LIST_SHRS")),          # 상장주식수
        _num(item.get("MKTCAP")),             # 시가총액
    )


def fetch_daily(bas_dt: str) -> list[tuple]:
    """기준일 하나의 3시장 전 종목 시세 → 적재 튜플 목록 (휴장일이면 빈 리스트)."""
    rows: list[tuple] = []
    for i, (endpoint, label) in enumerate(ENDPOINTS):
        if i:
            time.sleep(CALL_INTERVAL)
        rows.extend(_to_row(item, label) for item in _get(endpoint, bas_dt))
    return rows

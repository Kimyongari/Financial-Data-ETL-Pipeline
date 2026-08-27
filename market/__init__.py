"""시장 시세 접근 계층 — 공공데이터포털 금융위원회_주식시세정보.

    client.py   getStockPriceInfo 호출·정규화 (기준일 하나 → 전 종목 시세)

의존 규칙: dart 패키지와 같다 — **어디에도 의존하지 않는다** (Airflow 도,
db 패키지도 import 하지 않는다). db 가 market 을 import 하는 것은 허용,
그 반대는 금지.
"""
from .client import COLUMNS, MarketApiError, fetch_daily

__all__ = ["COLUMNS", "MarketApiError", "fetch_daily"]

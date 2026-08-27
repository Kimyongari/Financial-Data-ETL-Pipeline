"""
### market_daily_stock — 일별 전 종목 시세 적재

매일 아침(평일 08:00 KST) 시계 스케줄 — 공시 체인과 별개의 뿌리 DAG 다.
KRX Open API 일별매매정보(유가증권·코스닥·코넥스 3개 엔드포인트)에서 기준일
하나당 전 종목 시세를 받아 `market.daily_stock`(일별 시세)에 UPSERT 한다.
KRX 는 **전일(T-1)까지만 제공**하므로 아침 실행이 전 영업일을 채우는 구조다.

```
load                       시작일 결정 → 날짜마다 전 종목 호출 → UPSERT
      │                      · 시작일 = 마지막 적재 거래일 + 1 (증분·자가치유)
      │                      · 테이블이 비어 있으면 2020-01-02 (공시 5개년과 정렬)
      │                      · 종료일 = 어제 (KRX 는 T-1 까지만 제공)
      │                      · 휴장일·미공표일은 빈 응답 → 건너뜀 (다음 실행이 이어받음)
      ▼
summarize                  집계 + Asset 발행
```

자가치유 구조: 시작일이 항상 "마지막 적재일 + 1"이라, 오늘 데이터가 아직
공표 전이거나 실행이 며칠 죽어 있어도 다음 실행이 빠진 날짜를 전부 따라잡는다.
전량 백필도 같은 경로다 — 첫 실행이 2020-01-02 부터 어제까지 돈다 (~1,650
거래일 × 3콜(시장별) ≈ 5,000콜).

필요 환경변수: KRX_API_KEY (KRX Open API 인증키 — 헤더 AUTH_KEY 로 전송.
서비스 3종(유가증권·코스닥·코넥스 일별매매정보)에 이용신청이 돼 있어야 한다).
테스트: Trigger w/ config `{"begin": "20260820", "end": "20260826"}`.
"""
from __future__ import annotations

import logging
import time
from datetime import date, timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task
from db import repo
from market import MarketApiError, fetch_daily

from pipeline_assets import DAILY_STOCK_ASSET

log = logging.getLogger(__name__)

DEFAULT_BEGIN = date(2020, 1, 2)   # 공시 수집 범위(2020~)와 정렬
CALL_INTERVAL = 0.3                # 날짜 사이 간격 — 백필 때 서버 배려 (시장 간은 client 가 쉼)


@dag(
    dag_id="market_daily_stock",
    description="KRX 일별매매정보 3시장 → market.daily_stock (일별 시세, 증분 자가치유)",
    schedule="0 8 * * 1-5",        # 평일 08:00 KST — KRX 는 T-1 제공이라 아침에 전일을 수집
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=10)},
    tags=["market", "daily_stock"],
    params={"begin": "", "end": ""},   # YYYYMMDD — 비우면 증분(마지막+1 ~ 오늘)
    doc_md=__doc__,
)
def market_daily_stock():

    @task(execution_timeout=timedelta(hours=3))   # 전량 백필(~1,650콜)도 넉넉히
    def load() -> dict:
        ctx = get_current_context()
        p_begin, p_end = ctx["params"].get("begin"), ctx["params"].get("end")

        today = pendulum.now("Asia/Seoul").date()
        if p_begin:
            begin = date.fromisoformat(f"{p_begin[:4]}-{p_begin[4:6]}-{p_begin[6:]}")
        else:
            last = repo.daily_stock_max_date()
            begin = (last + timedelta(days=1)) if last else DEFAULT_BEGIN
        # KRX 는 T-1 까지만 제공 — 오늘을 조회해 봐야 항상 빈 응답이다
        end = (date.fromisoformat(f"{p_end[:4]}-{p_end[4:6]}-{p_end[6:]}")
               if p_end else today - timedelta(days=1))

        total_days = (end - begin).days + 1
        log.info("수집 범위 %s ~ %s (%d일)", begin, end, max(total_days, 0))
        stats = {"days_tried": 0, "days_loaded": 0, "rows_upserted": 0,
                 "rows_inserted": 0, "api_calls": 0}

        d = begin
        while d <= end:
            if d.weekday() < 5:                      # 주말은 호출 자체를 생략
                rows = fetch_daily(bas_dt = d.strftime("%Y%m%d"))
                stats["api_calls"] += 3          # 시장별 3콜
                stats["days_tried"] += 1
                if rows:
                    r = repo.upsert_daily_stocks(rows = rows)
                    stats["days_loaded"] += 1
                    stats["rows_upserted"] += len(rows)
                    stats["rows_inserted"] += r["inserted"]
                if stats["days_tried"] % 50 == 0:
                    log.info("진행 %s — %d일 시도 · %d일 적재 · %s행",
                             d, stats["days_tried"], stats["days_loaded"],
                             f"{stats['rows_upserted']:,}")
                time.sleep(CALL_INTERVAL)
            d += timedelta(days=1)

        log.info("적재 완료 %s", stats)
        return stats

    @task(outlets=[DAILY_STOCK_ASSET])
    def summarize(loaded: dict) -> dict:
        t = repo.daily_stock_counts()
        log.info("── daily_stock 적재 요약 ──")
        log.info("  이번 실행: %d일 적재 · %s행 UPSERT (신규 %s) · %d콜",
                 loaded["days_loaded"], f"{loaded['rows_upserted']:,}",
                 f"{loaded['rows_inserted']:,}", loaded["api_calls"])
        log.info("  테이블: %s행 · 종목 %s · 거래일 %s (%s ~ %s)",
                 f"{t['rows']:,}", f"{t['stocks']:,}", f"{t['days']:,}",
                 t["first_date"], t["last_date"])
        return {**loaded, "table": t}

    summarize(load())


market_daily_stock()

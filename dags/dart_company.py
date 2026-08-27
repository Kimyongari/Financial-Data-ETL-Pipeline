"""
### dart_company — 상장사 기업개황 적재

Asset `dart://corp_list` 를 구독한다 — dart_corp_list 가 성공할 때마다 실행.
`dart.corp_list` 에서 현존 상장사(약 3,900곳)를 읽어 회사마다 `company.json` 을
호출하고 `dart.company` 에 UPSERT 한다. 성공하면 `dart://company` 에 이벤트가
찍혀 dart_report_meta 가 출발한다.

```
list_batches               corp_list 에서 상장사 → 배치 (API 콜 없음)
      │  (동적 태스크 매핑)
      ▼
load_chunk × N             회사마다 company.json → 정규화 → UPSERT
      ▼
summarize                  집계 → Asset 이벤트
```

호출량: 상장사 수만큼 (약 3,900콜/일).
테스트: Trigger w/ config `{"limit": 30}` → 상장사 30곳만.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task
from dart import NO_DATA, config, make_client
from dart.datas import chunked
from dart.normalize import normalize_company
from db import repo

from pipeline_assets import COMPANY_ASSET, CORP_LIST_ASSET

log = logging.getLogger(__name__)


@dag(
    dag_id="dart_company",
    description="company.json → dart.company (corp_list 갱신에 연쇄)",
    schedule=[CORP_LIST_ASSET],   # 시계가 아니라 앞 DAG 의 성공에 반응한다
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["dart", "opendart", "company"],
    params={"limit": 0},
    doc_md=__doc__,
)
def dart_company():

    @task(execution_timeout=timedelta(minutes=3))
    def list_batches() -> list[list[str]]:
        """corp_list 테이블에서 상장사를 읽어 배치로 자른다 (API 콜 없음)."""
        ctx = get_current_context()
        limit = int(ctx["params"].get("limit") or 0)

        codes = repo.listed_corp_codes()
        if not codes:
            raise RuntimeError("corp_list 에 상장사가 없다 — dart_corp_list 를 먼저 확인할 것")
        if limit:
            codes = codes[:limit]
            log.warning("limit=%d — 상장사 %d곳만 처리", limit, len(codes))

        batches = chunked(items = codes, size = config.chunk_size())
        log.info("상장사 %s곳 → 배치 %d개", f"{len(codes):,}", len(batches))
        return batches

    @task(
        pool="opendart_api",   # 전 DAG 공용 슬롯 — 파이프라인 합산 분당 호출 상한
        retries=2,
        retry_delay=timedelta(minutes=2),
        execution_timeout=timedelta(minutes=20),
    )
    def load_chunk(codes: list[str]) -> dict:
        """배치 하나 — 회사마다 company.json 을 받아 UPSERT 한다."""
        client = make_client()
        rows: list[tuple] = []
        no_data = 0
        warnings: list[str] = []

        for code in codes:
            resp = client.call_json(path = "company.json", corp_code = code)
            if str(resp.get("status")) == NO_DATA:
                no_data += 1          # 정상 응답 — 재시도 금지
                continue
            row, warn = normalize_company(raw = resp)
            warnings.extend(warn)
            if row is not None:
                rows.append(row)

        result = repo.upsert_companies(rows = rows)
        for w in warnings[:10]:
            log.warning(w)
        stats = {"requested": len(codes), "upserted": len(rows),
                 "inserted": result["inserted"], "updated": result["updated"],
                 "no_data": no_data, "warnings": len(warnings),
                 "api_calls": client.stats()["calls"]}
        log.info("배치 완료 %s", stats)
        return stats

    @task(outlets=[COMPANY_ASSET])   # 성공하면 dart_report_meta 가 출발한다
    def summarize(batches: list[dict]) -> dict:
        agg = {k: sum(b[k] for b in batches if b)
               for k in ("requested", "upserted", "inserted", "updated",
                         "no_data", "warnings", "api_calls")}
        table = repo.company_counts()

        log.info("═══ dart.company(상장사 개황) 적재 요약 ═══")
        log.info("  이번 실행: 요청 %s곳 → UPSERT %s (신규 %s · 갱신 %s) · 데이터 없음 %s · 호출 %s콜",
                 f"{agg['requested']:,}", f"{agg['upserted']:,}", f"{agg['inserted']:,}",
                 f"{agg['updated']:,}", f"{agg['no_data']:,}", f"{agg['api_calls']:,}")
        log.info("  테이블 누계: 전체 %s개사 — 현재 상장 %s (유가·코스닥·코넥스) · 상장폐지 등 기타(E) %s",
                 f"{table['total']:,}", f"{table['currently_listed']:,}",
                 f"{table['total'] - table['currently_listed']:,}")

        if agg["upserted"] == 0:
            raise RuntimeError("적재 0건 — 인증키나 API 응답을 확인할 것 "
                               "(실패 시 Asset 이벤트가 안 찍혀 뒤 DAG 도 멈춘다)")
        return {"batches": len(batches), **agg, "table": table}

    summarize(load_chunk.expand(codes=list_batches()))


dart_company()

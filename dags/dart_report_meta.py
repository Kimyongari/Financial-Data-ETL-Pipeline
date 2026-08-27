"""
### dart_report_meta — 정기공시 목록 적재

Asset `dart://company` 를 구독한다 — dart_company 가 성공할 때마다 실행.
회사마다 정기공시(`pblntf_ty='A'`) 목록을 `list.json` 으로 받아
`dart.report_meta` 에 UPSERT 한다. 성공하면 `dart://report_meta` 에 이벤트가
찍혀 **원문(dart_report_origin)과 재무(dart_fin_stmt)가 동시에** 출발한다.

```
list_batches               dart.company 전 회사 → 배치 (API 콜 없음)
      │  (동적 태스크 매핑)
      ▼
load_chunk × N             회사마다 list.json → 정규화 → UPSERT
      ▼                    (신규 공시는 doc/fin_status='pending' 으로 들어간다)
summarize                  집계 → Asset 이벤트
```

메타는 매번 전 회사를 다시 받는다 — 회사당 1~2콜로 싸고, 정정공시가 새
rcept_no 로 나타나는 걸 잡는 유일한 방법이다. 원문·재무의 "무엇을 받을지"는
여기서 만든 pending 상태가 결정하므로, 이 DAG 가 파이프라인의 관제탑을 채운다.

테스트: Trigger w/ config `{"limit": 2}` → 회사 2곳만. `bgn_de` 로 시작일 변경.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task
from dart import config, make_client
from dart.datas import chunked, get_reports_meta
from dart.normalize import normalize_report_meta
from db import repo

from pipeline_assets import COMPANY_ASSET, REPORT_META_ASSET

log = logging.getLogger(__name__)


@dag(
    dag_id="dart_report_meta",
    description="list.json → dart.report_meta (company 갱신에 연쇄)",
    schedule=[COMPANY_ASSET],
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["dart", "opendart", "report_meta"],
    params={"limit": 0, "bgn_de": "20200101"},
    doc_md=__doc__,
)
def dart_report_meta():

    @task(execution_timeout=timedelta(minutes=3))
    def list_batches() -> list[list[str]]:
        """dart.company 전 회사를 배치로 자른다 (API 콜 없음)."""
        ctx = get_current_context()
        limit = int(ctx["params"].get("limit") or 0)

        codes = [code for code, _name in repo.company_codes()]
        if not codes:
            raise RuntimeError("dart.company 가 비어 있다 — dart_company 를 먼저 확인할 것")
        if limit:
            codes = codes[:limit]
            log.warning("limit=%d — 회사 %d곳만 처리", limit, len(codes))

        batches = chunked(items = codes, size = config.chunk_size())
        log.info("회사 %s곳 → 배치 %d개", f"{len(codes):,}", len(batches))
        return batches

    @task(
        pool="opendart_api",
        retries=2,
        retry_delay=timedelta(minutes=2),
        execution_timeout=timedelta(minutes=20),
    )
    def load_chunk(codes: list[str]) -> dict:
        """배치 하나 — 회사마다 공시 목록을 받아 UPSERT 한다."""
        ctx = get_current_context()
        bgn_de = str(ctx["params"].get("bgn_de") or "20200101")

        client = make_client()
        rows: list[tuple] = []
        warnings: list[str] = []

        for code in codes:
            for raw in get_reports_meta(client = client, corp_code = code, bgn_de = bgn_de):
                row, warn = normalize_report_meta(raw = raw)
                warnings.extend(warn)
                if row is not None:
                    rows.append(row)

        result = repo.upsert_reports_meta(rows = rows)
        for w in warnings[:10]:
            log.warning(w)
        stats = {"corps": len(codes), "upserted": len(rows),
                 "inserted": result["inserted"], "warnings": len(warnings),
                 "api_calls": client.stats()["calls"]}
        log.info("배치 완료 %s — 신규 공시 %d건이 pending 으로 들어감",
                 stats, result["inserted"])
        return stats

    @task(outlets=[REPORT_META_ASSET])   # 성공하면 원문·재무 DAG 가 동시에 출발
    def summarize(batches: list[dict]) -> dict:
        agg = {k: sum(b[k] for b in batches if b)
               for k in ("corps", "upserted", "inserted", "warnings", "api_calls")}
        table = repo.report_counts()

        t = table
        log.info("═══ dart.report_meta(공시 목록) 적재 요약 ═══")
        log.info("  이번 실행: 회사 %s곳 조회 → 공시 UPSERT %s건 (신규 %s — 원문·재무 수집 대기로 자동 등록) · 호출 %s콜",
                 f"{agg['corps']:,}", f"{agg['upserted']:,}",
                 f"{agg['inserted']:,}", f"{agg['api_calls']:,}")
        log.info("  테이블 누계: 공시 %s건 · %s개사 · 정정공시 %s건",
                 f"{t['meta']:,}", f"{t['corps']:,}", f"{t['amended']:,}")
        log.info("  원문 수집 상태: 확보 %s (%.1f%%) · 대기 %s · 원문없음 %s · 실패 %s",
                 f"{t['doc_done']:,}", 100.0 * t['doc_done'] / t['meta'],
                 f"{t['doc_pending']:,}", f"{t['doc_not_available']:,}", f"{t['doc_failed']:,}")
        log.info("  재무 수집 상태: 확보 %s (%.1f%%) · 대기 %s · 재무없음 %s · 실패 %s",
                 f"{t['fin_done']:,}", 100.0 * t['fin_done'] / t['meta'],
                 f"{t['fin_pending']:,}", f"{t['fin_not_available']:,}", f"{t['fin_failed']:,}")

        if agg["upserted"] == 0:
            raise RuntimeError("메타 0건 — 인증키나 API 응답을 확인할 것")
        return {"batches": len(batches), **agg}

    summarize(load_chunk.expand(codes=list_batches()))


dart_report_meta()

"""
### dart_report_origin — 공시 원문 적재

Asset `dart://report_meta` 를 구독한다 — dart_report_meta 가 성공할 때마다 실행.
`doc_status='pending'` 인 보고서만 `document.xml` 로 내려받아
`dart.report_origin` 에 적재하고 상태를 되적는다. 파이프라인의 잎(leaf) —
뒤에 연쇄되는 DAG 가 없어 Asset 을 찍지 않는다.

```
list_batches               pending 보고서가 있는 회사만 → 배치 (API 콜 없음)
      │  (동적 태스크 매핑)
      ▼
load_chunk × N             보고서마다 document.xml → report_origin UPSERT
      ▼                    → doc_status 갱신 (done / not_available / failed)
summarize                  집계
```

원문은 불변이라 pending 만 받는다 — 밀린 게 없는 날은 배치 0개로 즉시 끝난다.
실패는 doc_err 에 사유가 남고, 재시도는 해당 행을 'pending' 으로 되돌리면 된다.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, task
from dart import DartError, DocumentNotAvailable, config, make_client
from dart.datas import chunked, get_report
from dart.normalize import normalize_report_origin
from db import repo

from pipeline_assets import REPORT_META_ASSET

log = logging.getLogger(__name__)

# 원문 UPSERT 를 모아 보내는 단위. 건당 수 MB 라 크게 잡으면 메모리가 부담이다.
FLUSH_SIZE = 10


@dag(
    dag_id="dart_report_origin",
    description="document.xml → dart.report_origin (report_meta 갱신에 연쇄)",
    schedule=[REPORT_META_ASSET],
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["dart", "opendart", "report_origin"],
    doc_md=__doc__,
)
def dart_report_origin():

    @task(execution_timeout=timedelta(minutes=3))
    def list_batches() -> list[list[str]]:
        """원문이 밀린 보고서가 있는 회사만 골라 배치로 자른다."""
        codes = repo.corps_with_pending_docs()
        batches = chunked(items = codes, size = config.report_chunk_size())
        log.info("원문 대기 보유 회사 %s곳 → 배치 %d개 (없으면 이 실행은 여기서 끝)",
                 f"{len(codes):,}", len(batches))
        return batches

    @task(
        pool="opendart_api",
        retries=2,
        retry_delay=timedelta(minutes=2),
        # 원문은 건당 수 MB — 시간은 호출 수가 아니라 다운로드가 결정한다
        execution_timeout=timedelta(minutes=60),
    )
    def load_chunk(codes: list[str]) -> dict:
        """배치 하나 — pending 보고서를 내려받아 적재하고 상태를 되적는다."""
        client = make_client()
        targets = repo.pending_doc_metas(corp_codes = codes)
        log.info("배치 %d곳 — 내려받을 원문 %d건", len(codes), len(targets))

        buf: list[tuple] = []
        done_marks: list[tuple] = []
        fail_marks: list[tuple] = []
        warnings: list[str] = []
        loaded = 0

        def flush() -> None:
            nonlocal loaded
            if buf:
                repo.upsert_reports_origin(rows = buf)
                repo.mark_doc_status(updates = done_marks)
                loaded += len(buf)
                buf.clear()
                done_marks.clear()

        for i, meta in enumerate(targets, start = 1):
            rcept_no = meta["rcept_no"]
            try:
                report = get_report(client = client, report_meta = meta)
            except DocumentNotAvailable as e:
                # 원문이 서버에 없는 공시(status 014) — 오류가 아니라 상태다
                fail_marks.append(("not_available", str(e)[:500], rcept_no))
                continue
            except DartError as e:
                warnings.append(f"{rcept_no}: 원문 수신 실패 — {e}")
                fail_marks.append(("failed", str(e)[:500], rcept_no))
                continue
            # AllKeysExhausted 는 잡지 않는다 — 키 소진이면 배치를 멈추는 게 맞다

            row, warn = normalize_report_origin(report = report)
            warnings.extend(warn)
            if row is None:
                fail_marks.append(("failed", (warn or ["정규화 실패"])[0][:500], rcept_no))
                continue

            buf.append(row)
            done_marks.append(("done", None, rcept_no))
            if len(buf) >= FLUSH_SIZE:
                flush()
            if i % 100 == 0:
                log.info("진행 %d/%d (적재 %d)", i, len(targets), loaded)
        flush()
        repo.mark_doc_status(updates = fail_marks)

        for w in warnings[:10]:
            log.warning(w)
        stats = {"corps": len(codes), "targets": len(targets), "loaded": loaded,
                 "not_available_or_failed": len(fail_marks),
                 "warnings": len(warnings), "api_calls": client.stats()["calls"]}
        log.info("배치 완료 %s", stats)
        return stats

    @task
    def summarize(batches: list[dict]) -> dict:
        agg = {k: sum(b[k] for b in batches if b)
               for k in ("corps", "targets", "loaded", "not_available_or_failed",
                         "warnings", "api_calls")}
        table = repo.report_counts()

        t = table
        log.info("═══ dart.report_origin(공시 원문) 적재 요약 ═══")
        log.info("  이번 실행: 대기 %s건 중 적재 %s · 원문없음/실패 %s · 호출 %s콜",
                 f"{agg['targets']:,}", f"{agg['loaded']:,}",
                 f"{agg['not_available_or_failed']:,}", f"{agg['api_calls']:,}")
        log.info("  테이블 누계: 원문 %s행 — 전체 공시 %s건의 %.1f%% 확보",
                 f"{t['origin']:,}", f"{t['meta']:,}", 100.0 * t['origin'] / t['meta'])
        log.info("  잔여: 대기 %s · 원문없음(재시도 안 함) %s · 실패(재시도 대상) %s",
                 f"{t['doc_pending']:,}", f"{t['doc_not_available']:,}", f"{t['doc_failed']:,}")
        # 밀린 게 없던 날(대상 0건)은 정상이므로 실패시키지 않는다
        return {"batches": len(batches), **agg, "table": table}

    summarize(load_chunk.expand(codes=list_batches()))


dart_report_origin()

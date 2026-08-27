"""
### dart_fin_stmt — 재무제표 전계정 적재

Asset `dart://report_meta` 를 구독한다 — dart_report_meta 가 성공할 때마다,
dart_report_origin 과 **동시에** 실행된다 (둘 다 잎 DAG, 서로 독립).

`fin_status='pending'` 인 보고서가 있는 회사만 `fnlttSinglAcntAll.json` 을
호출해 `dart.fin_stmt` 에 UPSERT 하고, 응답에 들어 있는 reprt_code·bsns_year 로
`report_meta` 의 빈 컬럼을 역채움한다 (report_nm 파싱은 금지 규칙 — 이게 유일한 경로).

```
list_batches               pending 보고서가 있는 회사만 → 배치 (API 콜 없음)
      │  (동적 태스크 매핑)
      ▼
load_chunk × N             회사마다:
      │                      ① pending 보고서의 접수 연도로 조회 범위 산출
      │                      ② (연도 × 개별/연결 × 4보고서) 조합 호출
      │                      ③ 정규화 → fin_stmt UPSERT → fin_status 갱신
      │                    배치 끝에 ④ report_meta.reprt_code/bsns_year 역채움
      ▼
summarize                  집계
```

상태 규칙: 성공 → done · 조합 전부 없음 → not_available · 오류 → failed+fin_err
· 키 소진 → 배치 중단(pending 이 남아 다음 실행이 이어받는다).
테스트: Trigger w/ config `{"limit": 2}`. 시작 연도는 Variable `dart_stmt_begin_year`.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task
from dart import DartError, config, make_client
from dart.datas import chunked, get_stmts
from dart.normalize import normalize_fin_stmt
from db import repo

from pipeline_assets import FIN_STMT_ASSET, REPORT_META_ASSET

log = logging.getLogger(__name__)


@dag(
    dag_id="dart_fin_stmt",
    description="fnlttSinglAcntAll → dart.fin_stmt + report_meta 역채움 (report_meta 갱신에 연쇄)",
    schedule=[REPORT_META_ASSET],
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["dart", "opendart", "fin_stmt"],
    params={"limit": 0},
    doc_md=__doc__,
)
def dart_fin_stmt():

    @task(execution_timeout=timedelta(minutes=3))
    def list_batches() -> list[list[str]]:
        """재무가 밀린 보고서가 있는 회사만 골라 배치로 자른다."""
        ctx = get_current_context()
        limit = int(ctx["params"].get("limit") or 0)

        codes = repo.corps_with_pending_fins()
        if limit:
            codes = codes[:limit]
            log.warning("limit=%d — 회사 %d곳만 처리", limit, len(codes))

        batches = chunked(items = codes, size = config.report_chunk_size())
        log.info("재무 대기 보유 회사 %s곳 → 배치 %d개 (없으면 이 실행은 여기서 끝)",
                 f"{len(codes):,}", len(batches))
        return batches

    @task(
        pool="opendart_api",
        retries=2,
        retry_delay=timedelta(minutes=2),
        # 회사 10곳 × 최대 56콜 + 파싱·적재 — 넉넉히 잡는다
        execution_timeout=timedelta(minutes=60),
    )
    def load_chunk(codes: list[str]) -> dict:
        """배치 하나 — 회사마다 재무제표를 받아 적재하고 상태를 되적는다."""
        client = make_client()
        begin_floor = config.stmt_begin_year()

        pending = repo.pending_fin_metas(corp_codes = codes)
        log.info("배치 %d곳 중 pending 보고서 보유 %d곳", len(codes), len(pending))

        warnings: list[str] = []
        stats = {"corps": len(codes), "rows_upserted": 0, "rows_inserted": 0,
                 "metas_done": 0, "metas_not_available": 0, "metas_failed": 0,
                 "meta_keys_backfilled": 0, "warnings": 0, "api_calls": 0}

        for i, (corp_code, metas) in enumerate(pending.items(), start = 1):
            corp_name = metas[0].get("corp_name") or corp_code
            # pending 보고서의 접수 연도로 조회 범위를 좁힌다
            # (사업보고서는 다음 해 3월에 나오므로 접수연도 - 1 까지)
            years = {m["rcept_dt"].year for m in metas}
            begin = min(max(min(years) - 1, begin_floor), max(years))
            end = max(years)

            log.info("[%d/%d] %s(%s) — %d~%d년 조회 (pending 보고서 %d건)",
                     i, len(pending), corp_name, corp_code, begin, end, len(metas))
            try:
                raw_rows = get_stmts(client = client, corp_code = corp_code,
                                     begin_year = begin, end_year = end,
                                     corp_name = corp_name)
            except DartError as e:
                warnings.append(f"{corp_name}({corp_code}): 재무 조회 실패 — {e}")
                repo.mark_fin_status(updates = [
                    ("failed", str(e)[:500], m["rcept_no"]) for m in metas])
                stats["metas_failed"] += len(metas)
                continue
            # AllKeysExhausted 는 잡지 않는다 — 키 소진이면 배치를 멈추는 게 맞다

            if not raw_rows:
                log.info("[%d/%d] %s — 재무제표 없음 → 보고서 %d건 not_available",
                         i, len(pending), corp_name, len(metas))
                repo.mark_fin_status(updates = [
                    ("not_available", None, m["rcept_no"]) for m in metas])
                stats["metas_not_available"] += len(metas)
                continue

            rows: list[tuple] = []
            for raw in raw_rows:
                row, warn = normalize_fin_stmt(raw = raw)
                warnings.extend(warn)
                if row is not None:
                    rows.append(row)

            result = repo.upsert_fin_stmts(rows = rows)
            repo.mark_fin_status(updates = [
                ("done", None, m["rcept_no"]) for m in metas])
            log.info("[%d/%d] %s — %s행 적재 (신규 %s) → 보고서 %d건 done",
                     i, len(pending), corp_name, f"{len(rows):,}",
                     f"{result['inserted']:,}", len(metas))
            stats["rows_upserted"] += len(rows)
            stats["rows_inserted"] += result["inserted"]
            stats["metas_done"] += len(metas)

        # 응답에 들어 있던 reprt_code·bsns_year 로 report_meta 의 빈 컬럼을 채운다
        filled = repo.backfill_meta_report_keys(corp_codes = codes)
        if filled:
            log.info("report_meta 역채움 — reprt_code/bsns_year %s건", f"{filled:,}")

        for w in warnings[:10]:
            log.warning(w)
        stats["meta_keys_backfilled"] = filled
        stats["warnings"] = len(warnings)
        stats["api_calls"] = client.stats()["calls"]
        log.info("배치 완료 %s", stats)
        return stats

    @task(outlets=[FIN_STMT_ASSET])   # 성공하면 derived_calc_metrics 가 출발한다
    def summarize(batches: list[dict]) -> dict:
        agg = {k: sum(b[k] for b in batches if b)
               for k in ("corps", "rows_upserted", "rows_inserted", "metas_done",
                         "metas_not_available", "metas_failed",
                         "meta_keys_backfilled", "warnings", "api_calls")}
        table = repo.fin_stmt_counts()

        t = table
        total_metas = t['fin_done'] + t['fin_pending'] + t['fin_not_available'] + t['fin_failed']
        log.info("═══ dart.fin_stmt(재무제표 전계정) 적재 요약 ═══")
        log.info("  이번 실행: 회사 %s곳 → 계정 행 UPSERT %s (신규 %s) · report_meta 역채움 %s건 · 호출 %s콜",
                 f"{agg['corps']:,}", f"{agg['rows_upserted']:,}",
                 f"{agg['rows_inserted']:,}", f"{agg['meta_keys_backfilled']:,}",
                 f"{agg['api_calls']:,}")
        log.info("  이번 실행 보고서 처리: 확보 %s · 재무없음 %s · 실패 %s",
                 f"{agg['metas_done']:,}", f"{agg['metas_not_available']:,}",
                 f"{agg['metas_failed']:,}")
        log.info("  테이블 누계: 계정 %s행 · %s개사",
                 f"{t['rows']:,}", f"{t['corps']:,}")
        log.info("  재무 수집 상태(공시 %s건 기준): 확보 %s (%.1f%%) · 대기 %s · 재무없음 %s · 실패 %s",
                 f"{total_metas:,}", f"{t['fin_done']:,}",
                 100.0 * t['fin_done'] / max(total_metas, 1),
                 f"{t['fin_pending']:,}", f"{t['fin_not_available']:,}",
                 f"{t['fin_failed']:,}")
        # 밀린 게 없던 날(대상 0곳)은 정상이므로 실패시키지 않는다
        return {"batches": len(batches), **agg, "table": table}

    summarize(load_chunk.expand(codes=list_batches()))


dart_fin_stmt()

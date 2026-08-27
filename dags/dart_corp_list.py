"""
### dart_corp_list — 전체 법인 코드-이름 매핑 동기화

파이프라인의 **뿌리 DAG.** corpCode.xml 1콜로 전체 법인(비상장 포함, 약 11.9만)을
받아 `dart.corp_list` 와 diff 동기화한다. 성공하면 Asset `dart://corp_list` 에
이벤트가 찍혀 다음 DAG(dart_company)가 자동 실행된다.

```
sync (1 태스크, API 1콜)
  corpCode.xml → 정규화 → corp_list diff 동기화 (신규/변경/삭제분만 반영)
```

이 DAG 만 시계 스케줄(매일 07:00)을 갖는다 — 나머지 4개는 전부 Asset 체인으로
연쇄되므로, 파이프라인 전체의 실행 주기는 여기서 정해진다.
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, task
from dart import make_client
from dart.datas import fetch_corp_list
from dart.normalize import normalize_corp
from db import repo

from pipeline_assets import CORP_LIST_ASSET

log = logging.getLogger(__name__)


@dag(
    dag_id="dart_corp_list",
    description="corpCode.xml → dart.corp_list 전문 diff 동기화 (파이프라인 뿌리)",
    schedule="0 7 * * *",   # 매일 07:00 (Asia/Seoul) — 파이프라인 전체의 시작점
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
    tags=["dart", "opendart", "corp_list"],
    doc_md=__doc__,
)
def dart_corp_list():

    @task(
        pool="opendart_api",
        execution_timeout=timedelta(minutes=15),
        outlets=[CORP_LIST_ASSET],   # 성공하면 dart_company 가 출발한다
    )
    def sync() -> dict:
        """corpCode.xml 전문을 받아 corp_list 와 diff 동기화한다."""
        client = make_client()
        corps = fetch_corp_list(client = client)

        rows: list[tuple] = []
        warnings: list[str] = []
        for c in corps:
            row, warn = normalize_corp(raw = c)
            warnings.extend(warn)
            if row is not None:
                rows.append(row)

        synced = repo.sync_corp_list(rows = rows)
        counts = repo.corp_list_counts()

        log.info("── corp_list 동기화 요약 ──")
        log.info("  전문           %s건 (정규화 제외 %d건)",
                 f"{synced['snapshot']:,}", len(corps) - len(rows))
        log.info("  신규 %s / 변경 %s / 삭제 마킹 %s",
                 f"{synced['inserted']:,}", f"{synced['updated']:,}", f"{synced['deleted']:,}")
        log.info("  테이블: 전체 %s행 (현존 %s · 상장 %s · 삭제 %s)",
                 f"{counts['total']:,}", f"{counts['active']:,}",
                 f"{counts['listed']:,}", f"{counts['deleted']:,}")
        for w in warnings[:10]:
            log.warning(w)
        return {**synced, **counts}

    sync()


dart_corp_list()

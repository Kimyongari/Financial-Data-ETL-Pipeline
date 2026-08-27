"""
### derived_calc_metrics — 계산 파생지표 적재

Asset `dart://fin_stmt` 를 구독한다 — dart_fin_stmt 가 성공할 때마다 실행.
`dart.fin_stmt`(재무제표 전계정)에서 SQL 만으로 `derived.calc_metrics`
(계산 파생지표)를 채운다. **API 콜 0** — 전부 DB 안 계산이다.

컬럼 그룹마다 태스크를 분리했다 — 어느 지표에서 문제가 났는지 UI 에서
바로 보이고, 그 태스크만 다시 돌릴 수 있다:

```
seed → fill_income → fill_capex → fill_netdebt → fill_nci
     → fill_da_fca → fill_da_llm → fill_da_diff → fill_da_approx
     → fill_ebitda → summarize
```

da 사다리: fca(CF 확정) → llm(게이트 통과 파싱) → diff(같은 해 fca 누적
앵커 차감·비례) → approx(연간 프로레이트). 상위 등급이 하위를 대체한다.

태스크는 **직렬**이다 — 전부 같은 테이블을 UPDATE 하므로 병렬로 돌리면
서로 행 잠금을 기다리다 교착(deadlock)이 난다 (실측: 첫 실행에서
fill_income 이 deadlock 으로 죽음). 각 문장이 수초~수십초라 직렬로도 충분하다.

컬럼 그룹마다 태스크를 나눈 이유: 어느 지표에서 문제가 났는지 UI 에서 바로
보이고, 그 태스크부터만 다시 돌릴 수 있다. 모든 문장이 멱등
(UPDATE ... IS DISTINCT FROM 가드) — 몇 번을 돌려도 같다.
산식·화이트리스트: derived/sql.py, 감가상각 채움: docs/da-pipeline.md
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, task
from derived import repo

from pipeline_assets import FIN_STMT_ASSET

log = logging.getLogger(__name__)


@dag(
    dag_id="derived_calc_metrics",
    description="fin_stmt → derived.calc_metrics 계산 (fin_stmt 갱신에 연쇄, API 콜 0)",
    schedule=[FIN_STMT_ASSET],
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2),
                  "execution_timeout": timedelta(minutes=30)},
    tags=["derived", "calc_metrics"],
    doc_md=__doc__,
)
def derived_calc_metrics():

    @task
    def seed() -> int:
        """fin_stmt 의 (회사×연도×보고서×기준) 조합을 행으로 만든다."""
        n = repo.seed()
        log.info("뼈대 행 신규 %s건", f"{n:,}")
        return n

    @task
    def fill_income() -> int:
        n = repo.fill_income()
        log.info("손익 (revenue·net_income·ebit_op) 갱신 %s행", f"{n:,}")
        return n

    @task
    def fill_capex() -> int:
        n = repo.fill_capex()
        log.info("CAPEX 갱신 %s행", f"{n:,}")
        return n

    @task
    def fill_netdebt() -> int:
        n = repo.fill_netdebt()
        log.info("순차입금 갱신 %s행", f"{n:,}")
        return n

    @task
    def fill_nci() -> int:
        n = repo.fill_nci()
        log.info("비지배지분 갱신 %s행", f"{n:,}")
        return n

    @task
    def fill_da_fca() -> int:
        n = repo.fill_da_fca()
        log.info("da (fca 경로) 갱신 %s행", f"{n:,}")
        return n

    @task
    def fill_da_llm() -> int:
        n = repo.fill_da_llm()
        log.info("da (llm 경로) 보완 %s행", f"{n:,}")
        return n

    @task
    def fill_da_diff() -> int:
        n = repo.fill_da_diff()
        log.info("da (diff 차감·비례) 보완 %s행", f"{n:,}")
        return n

    @task
    def fill_da_approx() -> dict:
        r = repo.fill_da_approx()
        log.info("da (approx 근사) 당해연간 %s행 + 전년연간 %s행",
                 f"{r['same_year']:,}", f"{r['prev_year']:,}")
        return r

    @task
    def fill_ebitda() -> int:
        n = repo.fill_ebitda()
        log.info("ebitda_op 갱신 %s행", f"{n:,}")
        return n

    @task
    def summarize() -> dict:
        s = repo.calc_summary()
        total = s["rows"]

        def pct(n): return f"{n:,} ({100.0 * n / total:.1f}%)"

        log.info("═══ derived.calc_metrics — 전체 %s행 · %s개사 · %s ═══",
                 f"{total:,}", f"{s['corps']:,}", s["years"])
        log.info("── 파생 컬럼별 채움 (전체 행 대비) ──")
        log.info("  매출 revenue        %s", pct(s["revenue"]))
        log.info("  영업이익 ebit_op    %s", pct(s["ebit_op"]))
        log.info("  CAPEX capex         %s", pct(s["capex"]))
        log.info("  순차입금 net_debt_incl %s", pct(s["net_debt_incl"]))
        log.info("  감가상각 da         %s", pct(s["da"]))
        log.info("  EBITDA ebitda_op    %s  (= ebit_op·da 둘 다 있는 행)", pct(s["ebitda_op"]))
        log.info("  비지배지분 nci      %s", pct(s["nci"]))

        log.info("── da 채움 사다리 (신뢰도 순 — 상위가 하위를 대체) ──")
        labels = {"fca": "CF 계정 확정치 (파싱 없음, 사실상 정답)",
                  "llm": "원문 파싱 + 게이트 통과분",
                  "diff": "같은 해 fca 앵커 차감·비례 (근사)",
                  "approx": "연간 ÷4 비례 배분 (근사, 추세용)",
                  "산출불가": "근거 없음 → NULL (0 아님 — CF·원문 어디에도 없거나 게이트 기각)"}
        cov = repo.coverage()
        for src, cnt, ebitda_ok in cov:
            log.info("  %-8s %11s행  %s", src, f"{cnt:,}", labels.get(src, ""))

        f = repo.llm_funnel()
        log.info("── LLM 파싱 깔때기 (원문 %s건 대상) ──", f"{f['total']:,}")
        log.info("  파싱 성공 %s · 표없음 %s · 호출실패 %s · 대기 %s",
                 f"{f['done']:,}", f"{f['no_table']:,}",
                 f"{f['failed']:,}", f"{f['pending']:,}")
        log.info("  게이트 통과   %s  → da 에 반영되는 유일한 경로",
                 f"{f['passed']:,}")
        log.info("  게이트 기각   %s  → 값은 llm_da 에 보존, 다음 수동 트리거 때 재파싱(3회 상한)",
                 f"{f['rejected']:,}")
        log.info("  판정불가      %s  → 비교할 연간 앵커가 없어 판정 보류 — 앵커가 생기면 자동 재판정",
                 f"{f['undecided']:,}")
        return {"columns": s, "da_sources": {src: cnt for src, cnt, _ in cov},
                "llm_funnel": f}

    # 전부 같은 테이블 UPDATE — 직렬 체인 (병렬이면 deadlock, 실측)
    (seed() >> fill_income() >> fill_capex() >> fill_netdebt() >> fill_nci()
     >> fill_da_fca() >> fill_da_llm() >> fill_da_diff() >> fill_da_approx()
     >> fill_ebitda() >> summarize())


derived_calc_metrics()

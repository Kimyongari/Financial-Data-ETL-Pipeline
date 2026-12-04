"""
### derived_llm_da — LLM 감가상각 추출

**수동 트리거 전용** (schedule=None) — LLM 비용이 드는 작업이라 자동 연쇄에
넣지 않는다. `derived.calc_metrics`(계산 파생지표)에서 da 를 못 채운 보고서의
원문(`dart.report_origin`)에서 자산 변동표를 잘라 LLM 으로 감가상각 4성분을
추출하고, 산술 게이트 통과분만 da 에 반영한다.

```
seed_targets               da 없는 보고서 × 원문 있는 것 → llm_da 에 pending 등록
      │                    + 게이트 기각분을 pending 으로 되돌림 (재파싱, 시도 3회 상한)
      ▼
list_batches               pending 을 배치로 자름
      │  (동적 태스크 매핑)
      ▼
parse_chunk × N            원문 → 변동표 추출 → LLM → 4성분 저장 (done/no_table/failed)
      ▼
gate                       연간 da 대비 ÷4·÷2·×¾ 교차검증 → gate_passed 기록
      ▼
apply                      통과분만 calc_metrics.da 에 반영 (da_source='llm')
      ▼
summarize                  상태·통과율 리포트
```

필요 환경변수: LLM_API_KEY · LLM_MODEL (· 선택 LLM_BASE_URL — OpenAI 호환 서버).
테스트: Trigger w/ config `{"limit": 5}` → 원문 5건만 파싱.
기각분 재파싱을 끄려면 `{"retry_rejected": false}`, 상한 조정은 `{"retry_cap": N}`
(모델 라우팅이 비결정적이라 재시도마다 결과가 조금씩 달라진다 — 그게 재시도의 근거).
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pendulum
from airflow.sdk import dag, get_current_context, task
from derived import extract, llm, repo

log = logging.getLogger(__name__)

BATCH_SIZE = 50   # LLM 콜 배치 — 병렬은 LLM 쪽 rate limit 에 맞춰 조정


@dag(
    dag_id="derived_llm_da",
    description="report_origin → LLM 감가상각 추출 → calc_metrics.da 보완 (수동 트리거)",
    schedule=None,
    start_date=pendulum.datetime(2026, 8, 1, tz="Asia/Seoul"),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 1, "retry_delay": timedelta(minutes=2)},
    tags=["derived", "llm_da", "llm"],
    # limit 0 = 전체 pending (테스트용 5 등) · retry_rejected = 기각분 재파싱 여부
    # retry_cap = 건당 파싱 시도 상한 (같은 기각 건에 무한 재과금하지 않기 위한 방어)
    params={"limit": 0, "retry_rejected": True, "retry_cap": 3},
    doc_md=__doc__,
)
def derived_llm_da():

    @task
    def seed_targets() -> int:
        """신규 대상을 pending 등록하고, 게이트 기각분을 pending 으로 되돌린다."""
        ctx = get_current_context()
        n = repo.llm_seed_targets()
        log.info("신규 대상 %s건 등록", f"{n:,}")

        if ctx["params"].get("retry_rejected", True):
            cap = int(ctx["params"].get("retry_cap") or 3)
            r = repo.llm_reset_rejected(max_attempts = cap)
            if r:
                log.warning("게이트 기각 %s건 재파싱 대기로 전환 (시도 %d회 미만분) — LLM 비용 발생",
                            f"{r:,}", cap)
            n += r
        return n

    @task
    def list_batches(_seeded: int) -> list[list[str]]:
        ctx = get_current_context()
        limit = int(ctx["params"].get("limit") or 0)

        nos = repo.llm_pending_rcept_nos()
        if limit:
            nos = nos[:limit]
            log.warning("limit=%d — 원문 %d건만 파싱", limit, len(nos))
        batches = [nos[i:i + BATCH_SIZE] for i in range(0, len(nos), BATCH_SIZE)]
        log.info("pending %s건 → 배치 %d개", f"{len(nos):,}", len(batches))
        return batches

    @task(
        max_active_tis_per_dag=8,   # LLM 동시 호출 상한 — 429 가 잦아지면 낮출 것
        # 제공사 혼잡 시 건당 1분+ 실측 — 50건 배치가 60분을 넘겨 죽은 적 있다
        execution_timeout=timedelta(hours=3),
    )
    def parse_chunk(rcept_nos: list[str]) -> dict:
        """배치 하나 — 원문에서 변동표를 잘라 LLM 으로 추출해 저장한다."""
        llm.settings()   # 미설정이면 여기서 즉시 실패 — 헛돌지 않게
        # 재시도 배치는 이미 저장된 건을 건너뛴다 (타임아웃 부분 완료 대비)
        rcept_nos = repo.llm_still_pending(rcept_nos = rcept_nos)
        done = no_table = failed = 0
        tok_in = tok_out = 0

        for i, rcept_no in enumerate(rcept_nos, start = 1):
            rows = repo.llm_pending_rows(rcept_no = rcept_no)   # [(fs_div, 기준 수)]
            text = repo.origin_text(rcept_no = rcept_no)
            # 원문 하나에 연결·별도 주석이 함께 있다 — 기준마다 따로 잘라 따로 읽는다
            for fs_div, n_bases in rows:
                sec = extract.da_note_sections(file_cts = text, fs_div = fs_div) if text else None
                # 기준을 알 수 없는 입력(전문 스캔)은 그 보고서에 기준이 하나뿐일 때만 쓴다
                if sec and sec["fs_div"] is None and n_bases > 1:
                    sec = None
                if not sec:
                    repo.llm_save(rcept_no, fs_div, status = "no_table")
                    no_table += 1
                    continue
                try:
                    out = llm.extract_da(sections = sec["text"])
                except Exception as e:   # LLM 응답 이상·네트워크 — 건별 기록, 배치는 계속
                    repo.llm_save(rcept_no, fs_div, status = "failed", err = str(e)[:500])
                    failed += 1
                    continue
                # 단위는 원문 표 헤더가 모델 추측보다 우선한다
                repo.llm_save(rcept_no, fs_div, status = "done", model = out["model"],
                              da_ppe = out["da_ppe"], da_intang = out["da_intang"],
                              da_rou = out["da_rou"], da_invprop = out["da_invprop"],
                              unit = extract.resolve_unit(out["unit"], sec["units"]),
                              src_titles = " | ".join(sec["titles"])[:500])
                done += 1
                tok_in += out["prompt_tokens"]
                tok_out += out["completion_tokens"]
            if i % 10 == 0:
                log.info("진행 %d/%d (성공 %d · 표없음 %d · 실패 %d)",
                         i, len(rcept_nos), done, no_table, failed)

        stats = {"parsed": done, "no_table": no_table, "failed": failed,
                 "prompt_tokens": tok_in, "completion_tokens": tok_out}
        log.info("배치 완료 %s (토큰 입력 %s / 출력 %s)", stats,
                 f"{tok_in:,}", f"{tok_out:,}")
        return stats

    @task
    def gate(_batches: list[dict]) -> dict:
        """게이트(빈 값→규모→시계열→연간 대비→분기 규모) — 판정을 llm_da 에 기록한다.

        _batches 는 순서 고정용(모든 parse_chunk 완료 대기) — 내용은 안 쓴다.
        판정 대상은 DB 에서 직접 집는다: parse_status='done' AND gate_passed IS NULL
        (이전 런의 미판정 잔여분도 함께 처리된다).
        """
        r = repo.llm_gate()
        log.info("게이트 — 빈 값 기각 %s · 연간 규모판정 %s · 시계열 기각 %s · 분기 재판정 대상 %s · "
                 "분기(fca기준) %s · 분기(llm기준) %s · 분기(자산규모) %s",
                 f"{r['all_null_rejected']:,}", f"{r['annual_scale']:,}",
                 f"{r['annual_timeseries_rejected']:,}", f"{r['quarters_reopened']:,}",
                 f"{r['quarter_vs_fca']:,}",
                 f"{r['quarter_vs_llm']:,}", f"{r['quarter_scale']:,}")
        return r

    @task
    def apply(_gated: dict) -> int:
        """게이트 통과분만 calc_metrics.da 에 반영한다 (da_source='llm')."""
        n = repo.fill_da_llm()
        log.info("calc_metrics.da 보완 %s행", f"{n:,}")
        return n

    @task
    def summarize(applied: int) -> dict:
        f = repo.llm_funnel()
        log.info("═══ derived.llm_da(LLM 감가상각 추출) 요약 ═══")
        log.info("  이번 실행: calc_metrics.da 반영 %s행 (da_source='llm')", f"{applied:,}")
        log.info("── 누적 깔때기 (원문 %s건 대상) ──", f"{f['total']:,}")
        log.info("  파싱: 성공 %s (%.1f%%) · 표없음 %s · 호출실패 %s · 대기 %s",
                 f"{f['done']:,}", 100.0 * f['done'] / max(f['total'], 1),
                 f"{f['no_table']:,}", f"{f['failed']:,}", f"{f['pending']:,}")
        log.info("  게이트 통과   %s  → da 에 반영되는 유일한 경로", f"{f['passed']:,}")
        log.info("  게이트 기각   %s  → 값은 보존, 다음 수동 트리거 때 재파싱(시도 3회 상한)",
                 f"{f['rejected']:,}")
        log.info("  판정불가      %s  → 비교할 연간 앵커 없음 — 앵커 생기면 매 실행 무료 재판정",
                 f"{f['undecided']:,}")
        return {"applied": applied, **f}

    batches = list_batches(seed_targets())
    summarize(apply(gate(parse_chunk.expand(rcept_nos=batches))))


derived_llm_da()

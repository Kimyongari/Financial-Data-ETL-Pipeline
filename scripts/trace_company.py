#!/usr/bin/env python
"""load_chunk 안에서 데이터가 어떻게 변하는지 단계별로 찍어본다 — 학습용.

DAG 코드를 읽는 것보다 실제 값이 어떻게 바뀌는지 보는 게 빠르다.
DB 에 쓰지 않으므로 몇 번이든 돌려도 된다.

    uv run --env-file .env scripts/trace_company.py            # 3개사
    uv run --env-file .env scripts/trace_company.py -n 1       # 1개사만
    uv run --env-file .env scripts/trace_company.py --corp-code 00126380   # 삼성전자
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dart import config  # noqa: E402
from dart.client import NO_DATA, make_client  # noqa: E402
from dart.datas import chunked, fetch_corp_list, listed_only  # noqa: E402
from dart.normalize import COLUMNS, normalize_company  # noqa: E402
from db.sql import COMPANY_UPSERT as UPSERT  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

BAR = "═" * 78
DIM = "─" * 78

SHOW = ("corp_name", "stock_code", "corp_cls", "ceo_nm", "induty_code",
        "est_dt", "acc_mt", "ir_url")


def main() -> int:
    ap = argparse.ArgumentParser(description="load_chunk 데이터 흐름 추적 (DB 쓰기 없음)")
    ap.add_argument("-n", type=int, default=3, help="추적할 회사 수 (기본 3)")
    ap.add_argument("--corp-code", help="특정 고유번호만 추적")
    args = ap.parse_args()

    load_dotenv(dotenv_path = Path(__file__).resolve().parent.parent / ".env", override = False)
    if not config.api_keys():
        sys.exit("DART_API_KEY_1..N 이 없다. `--env-file .env` 를 붙일 것.")

    client = make_client()
    print(f"  설정: {config.describe()}\n")

    # ── 1. list_listed_corps 가 만드는 것 ────────────────────────────────
    if args.corp_code:
        codes_in = [args.corp_code]
        print(f"{BAR}\n[1] --corp-code 지정 — 목록 조회 생략\n{BAR}")
    else:
        print(f"{BAR}\n[1] list_listed_corps() 가 리턴하는 값\n{BAR}")
        listed = listed_only(corps = fetch_corp_list(client = client))
        codes = [c["corp_code"] for c in listed]
        batches = chunked(items = codes, size = 100)
        print("  타입      : list[list[str]]")
        print(f"  배치 개수 : {len(batches)}   (상장사 {len(codes):,}건 ÷ 배치 100건)")
        print(f"  batches[0]: {batches[0][:5]} … 총 {len(batches[0])}개")
        print(f"  batches[1]: {batches[1][:5]} … 총 {len(batches[1])}개")
        print("\n  → Airflow 는 이 리스트의 원소마다 load_chunk 인스턴스를 하나씩 만든다.")
        print(f"    load_chunk[0] … load_chunk[{len(batches)-1}]  (총 {len(batches)}개)")
        codes_in = batches[0][: args.n]

    # ── 2. load_chunk 루프 ──────────────────────────────────────────────
    print(f"\n{BAR}\n[2] load_chunk(codes = ...) 안에서 벌어지는 일\n{BAR}")
    print(f"  codes = {codes_in}")
    print("  ↑ 회사코드 문자열 리스트. 이게 이 태스크가 받는 전부다.\n")

    rows: list[tuple] = []
    no_data: list[str] = []
    warnings: list[str] = []

    for n, code in enumerate(codes_in, 1):
        print(DIM)
        print(f"  루프 {n}/{len(codes_in)} — code = {code!r}")
        print(DIM)

        resp = client.call_json(path = "company.json", corp_code = code)
        print(f"  ① API 응답 — dict, 키 {len(resp)}개, status={resp.get('status')!r}")
        for k in SHOW:
            print(f"       {k:<13} = {resp.get(k)!r}")

        if str(resp.get("status")) == NO_DATA:
            print("  → status 013(조회된 데이터 없음). no_data 에 담고 continue")
            no_data.append(code)
            continue

        row, warn = normalize_company(raw = resp)
        if row is None:
            print(f"  ② 정규화 실패 — 적재 불가: {warn}")
            continue

        print(f"  ② 정규화 — tuple {len(row)}개 (COLUMNS 순서), 경고 {len(warn)}개")
        for col, val in zip(COLUMNS, row, strict = True):
            note = ""
            if resp.get(col) == "" and val is None:
                note = "   ← '' 가 None 으로"
            elif col == "est_dt":
                note = f"   ← {resp.get('est_dt')!r} 가 date 객체로"
            elif resp.get(col) not in (None, val) and isinstance(val, str) and val != resp.get(col):
                note = f"   ← 원본 {resp.get(col)!r} 에서 정리"
            print(f"       {col:<15} = {val!r}{note}")
        for w in warn:
            print(f"       ⚠ {w}")
        warnings.extend(warn)

        rows.append(row)
        print(f"  ③ rows 에 누적 → {len(rows)}개  (아직 DB 로 보내지 않는다)")

    # ── 3. 루프가 끝난 뒤 ───────────────────────────────────────────────
    print(f"\n{BAR}\n[3] 루프 종료 — 여기서 처음 DB 로 간다\n{BAR}")
    print(f"  rows     : list[tuple] × {len(rows)}   → upsert_companies(rows = rows)")
    print(f"  no_data  : {no_data or '없음'}")
    print(f"  warnings : {len(warnings)}개")
    print(f"\n  행마다 INSERT 를 날리지 않는다. {len(rows)}개를 한 번에 보낸다:")
    print("   " + UPSERT.strip().split("ON CONFLICT")[0].replace("\n", "\n   ").rstrip())
    print("   ON CONFLICT (corp_code) DO UPDATE SET  …  (corp_code 빼고 전부 갱신)")
    print("   RETURNING (xmax = 0) AS inserted        ← 신규였는지 갱신이었는지 구분")
    print("\n  ※ 이 스크립트는 DB 에 쓰지 않는다. 실제 적재는")
    print("     uv run --env-file .env scripts/load_company.py --limit 3")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

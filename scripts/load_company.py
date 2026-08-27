#!/usr/bin/env python
"""company.json 적재를 로컬에서 실행한다 — Airflow 없이.

DAG(`dags/dart_company_daily.py`)와 **똑같은 dart/db 패키지 코드**를 부른다.
다른 건 오케스트레이션(스케줄·재시도·병렬)뿐이다. 그래서 로직을 여기서
고치고 확인한 뒤 DAG 를 돌리면 된다.

    # 접속 확인만
    uv run --env-file .env scripts/load_company.py --ping

    # 상장사 30건만 (API 30콜)
    uv run --env-file .env scripts/load_company.py --limit 30

    # API 는 호출하되 DB 에 쓰지 않음
    uv run --env-file .env scripts/load_company.py --limit 10 --dry-run

    # 전체 (약 3,900콜, 7분)
    uv run --env-file .env scripts/load_company.py
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

# 프로젝트 루트를 import 경로에 넣는다 — 컨테이너의 PYTHONPATH 와 같은 역할
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db  # noqa: E402
from dart import config  # noqa: E402
from dart.client import (  # noqa: E402
    NO_DATA,
    AllKeysExhausted,
    make_client,
)
from dart.datas import fetch_corp_list, listed_only  # noqa: E402
from dart.normalize import normalize_company  # noqa: E402
from db.repo import company_counts, upsert_companies  # noqa: E402
from dotenv import load_dotenv  # noqa: E402

log = logging.getLogger("load_company")


def main() -> int:
    ap = argparse.ArgumentParser(description="OpenDART 기업개요(상장사) 로컬 적재")
    ap.add_argument("--limit", type=int, default=0, help="처리할 상장사 수 (0=전체)")
    ap.add_argument("--interval", type=float, default=0.3, help="요청 간 최소 간격(초)")
    ap.add_argument("--batch", type=int, default=200, help="DB UPSERT 배치 크기")
    ap.add_argument("--dry-run", action="store_true", help="DB 에 쓰지 않음")
    ap.add_argument("--ping", action="store_true", help="DB 접속만 확인하고 종료")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)-18s %(message)s",
        datefmt="%H:%M:%S",
    )

    # 스크립트를 어디서 부르든 프로젝트 루트의 .env 를 읽는다.
    # (uv run --env-file 을 이미 썼다면 override=False 라 덮어쓰지 않는다)
    load_dotenv(dotenv_path = Path(__file__).resolve().parent.parent / ".env", override = False)

    try:
        info = db.ping()
    except Exception as e:
        print(f"\n  DB 접속 실패: {e}", file=sys.stderr)
        print("  스택이 떠 있는지 확인:  docker compose ps", file=sys.stderr)
        print(f"  대상: {db.masked_dsn()}", file=sys.stderr)
        return 1

    log.info("DB %s — %s / dart 스키마 테이블 %d개",
             info["target"], info["server"], info["dart_tables"])
    if args.ping:
        print(f"\n  {info}\n")
        return 0

    if not config.api_keys():
        print("\n  DART_API_KEY_1..N 이 없다. `--env-file .env` 를 붙였는지 확인할 것.",
              file = sys.stderr)
        return 1

    # --interval 을 주면 Variable/환경변수 대신 그 값을 쓴다.
    client = make_client(min_interval = args.interval)

    t0 = time.monotonic()
    log.info("corpCode.xml 수신 중…")
    listed = listed_only(corps = fetch_corp_list(client = client))
    codes = [c["corp_code"] for c in listed]
    if args.limit:
        codes = codes[: args.limit]
        log.warning("--limit %d 적용", args.limit)

    log.info("대상 %s건 — 예상 호출 %s콜", f"{len(codes):,}", f"{len(codes) + 1:,}")

    rows: list[tuple] = []
    stats = {"no_data": 0, "skipped": 0, "warnings": 0, "inserted": 0, "updated": 0}

    def flush() -> None:
        if not rows or args.dry_run:
            rows.clear()
            return
        r = upsert_companies(rows = rows)
        stats["inserted"] += r["inserted"]
        stats["updated"] += r["updated"]
        rows.clear()

    try:
        for i, code in enumerate(codes, 1):
            resp = client.call_json(path = "company.json", corp_code = code)
            if str(resp.get("status")) == NO_DATA:
                stats["no_data"] += 1
                continue

            row, warn = normalize_company(raw = resp)
            for w in warn:
                log.warning(w)
            stats["warnings"] += len(warn)
            if row is None:
                stats["skipped"] += 1
                continue

            rows.append(row)
            if len(rows) >= args.batch:
                flush()

            if i % 200 == 0 or i == len(codes):
                el = time.monotonic() - t0
                rate = i / el if el else 0
                eta = (len(codes) - i) / rate if rate else 0
                log.info("  %s/%s  (%.1f건/s, 남은 시간 %.0f초)",
                         f"{i:,}", f"{len(codes):,}", rate, eta)
        flush()
    except AllKeysExhausted as e:
        flush()
        log.error("인증키 소진 — 여기까지 적재하고 중단: %s", e)
        return 2
    except KeyboardInterrupt:
        flush()
        log.warning("중단됨 — 여기까지 적재 완료")
        return 130

    elapsed = time.monotonic() - t0
    ks = client.stats()

    print()
    print("── 적재 결과 " + "─" * 46)
    print(f"  대상            {len(codes):>8,}건")
    if args.dry_run:
        print("  DB 쓰기         (--dry-run 이라 생략)")
    else:
        print(f"  신규            {stats['inserted']:>8,}건")
        print(f"  갱신            {stats['updated']:>8,}건")
    print(f"  데이터 없음(013) {stats['no_data']:>7,}건")
    print(f"  적재 불가        {stats['skipped']:>7,}건")
    print(f"  정규화 경고      {stats['warnings']:>7,}건")
    print(f"  API 호출        {ks['calls']:>8,}콜   키 {ks['usable']}/{ks['keys']} 사용가능")
    print(f"  소요            {elapsed:>8.1f}초")
    if not args.dry_run:
        print("── dart.company " + "─" * 43)
        for k, v in company_counts().items():
            print(f"  {k:<18} {v}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

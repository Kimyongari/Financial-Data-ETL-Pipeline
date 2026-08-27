"""OpenDART 응답 → DB 적재값 정규화.

여기가 조용히 틀리기 쉬운 지점이다. 실측으로 확인된 두 가지:

1. OpenDART 는 값이 없을 때 `null` 이 아니라 `""` 또는 `"-"` 를 돌려준다.
   `dart.company` 는 CHECK 가 걸린 컬럼(stock_code/acc_mt/corp_cls)에서는
   `""` 를 **거부**하고, CHECK 가 없는 컬럼(jurir_no/bizr_no/text 계열)에서는
   **조용히 빈 문자열로 저장**한다. 둘 다 나쁘므로 여기서 None 으로 바꾼다.

2. 형식이 어긋난 값이 하나라도 있으면 execute_values 배치 전체가 죽는다.
   그래서 CHECK 대상 컬럼은 미리 검증하고, 어긋나면 None 으로 낮추면서
   경고를 남긴다. 버리는 게 아니라 기록해서 나중에 볼 수 있게 한다.
"""
from __future__ import annotations

import datetime as dt
import re

EMPTY = {"", "-", "―", "N/A", "n/a", "없음"}

RE_CORP_CODE = re.compile(r"^\d{8}$")
RE_STOCK_CODE = re.compile(r"^\d{6}$")
RE_ACC_MT = re.compile(r"^(0[1-9]|1[0-2])$")
CORP_CLS = {"Y", "K", "N", "E"}

# dart.company 적재 컬럼 순서 (db/sql.py 의 COMPANY_UPSERT 가 이 순서로 SQL 을 만든다)
COLUMNS = (
    "corp_code", "corp_name", "corp_name_eng", "stock_name", "stock_code",
    "ceo_nm", "corp_cls", "jurir_no", "bizr_no", "adres",
    "hm_url", "ir_url", "phn_no", "fax_no", "induty_code", "est_dt", "acc_mt",
)


def clean(v) -> str | None:
    """빈 문자열·플레이스홀더·공백만 있는 값을 None 으로."""
    if v is None:
        return None
    s = str(v).strip()
    return None if s in EMPTY else s


def to_date(v) -> dt.date | None:
    """YYYYMMDD → date. 형식이 아니면 None."""
    s = clean(v = v)
    if not s:
        return None
    s = s.replace("-", "").replace(".", "").replace("/", "")
    if not (len(s) == 8 and s.isdigit()):
        return None
    try:
        return dt.date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    except ValueError:
        return None


def digits_only(v) -> str | None:
    """법인등록번호·사업자등록번호에서 하이픈 등을 제거한다."""
    s = clean(v = v)
    if not s:
        return None
    d = re.sub(pattern = r"\D", repl = "", string = s)
    return d or None


def normalize_company(raw: dict) -> tuple[tuple | None, list[str]]:
    """company.json 응답 1건 → (DB 튜플, 경고 목록).

    적재할 수 없는 건이면 (None, 경고) 를 돌려준다.
    """
    warn: list[str] = []

    corp_code = clean(v = raw.get("corp_code"))
    if not corp_code or not RE_CORP_CODE.match(string = corp_code):
        return None, [f"corp_code 형식 불가: {raw.get('corp_code')!r} — 건너뜀"]

    # corp_name 은 NOT NULL 이다. 없으면 적재 자체가 불가능하다.
    corp_name = clean(v = raw.get("corp_name"))
    if not corp_name:
        return None, [f"{corp_code}: corp_name 이 비어 있음 — 건너뜀"]

    stock_code = clean(v = raw.get("stock_code"))
    if stock_code and not RE_STOCK_CODE.match(string = stock_code):
        warn.append(f"{corp_code}: stock_code={stock_code!r} 6자리 아님 → NULL")
        stock_code = None

    corp_cls = clean(v = raw.get("corp_cls"))
    if corp_cls and corp_cls not in CORP_CLS:
        warn.append(f"{corp_code}: corp_cls={corp_cls!r} 범위 밖 → NULL")
        corp_cls = None

    acc_mt = clean(v = raw.get("acc_mt"))
    if acc_mt:
        if acc_mt.isdigit() and len(acc_mt) == 1:      # '3' → '03'
            acc_mt = acc_mt.zfill(2)
        if not RE_ACC_MT.match(string = acc_mt):
            warn.append(f"{corp_code}: acc_mt={acc_mt!r} 01~12 아님 → NULL")
            acc_mt = None

    jurir_no = digits_only(v = raw.get("jurir_no"))
    if jurir_no and len(jurir_no) != 13:
        warn.append(f"{corp_code}: jurir_no 길이 {len(jurir_no)} (13 아님) → NULL")
        jurir_no = None

    bizr_no = digits_only(v = raw.get("bizr_no"))
    if bizr_no and len(bizr_no) != 10:
        warn.append(f"{corp_code}: bizr_no 길이 {len(bizr_no)} (10 아님) → NULL")
        bizr_no = None

    row = (
        corp_code,
        corp_name,
        clean(v = raw.get("corp_name_eng")),
        clean(v = raw.get("stock_name")),
        stock_code,
        clean(v = raw.get("ceo_nm")),
        corp_cls,
        jurir_no,
        bizr_no,
        clean(v = raw.get("adres")),
        clean(v = raw.get("hm_url")),
        clean(v = raw.get("ir_url")),
        clean(v = raw.get("phn_no")),
        clean(v = raw.get("fax_no")),
        clean(v = raw.get("induty_code")),
        to_date(v = raw.get("est_dt")),
        acc_mt,
    )
    assert len(row) == len(COLUMNS), "COLUMNS 와 튜플 길이가 어긋났다"
    return row, warn


# ─────────────────────────────────────────────────────────────────────────────
#  list.json → dart.report_meta
# ─────────────────────────────────────────────────────────────────────────────

RE_RCEPT_NO = re.compile(r"^\d{14}$")

# dart.report_meta 적재 컬럼 순서 (db/sql.py 의 REPORT_META_UPSERT 가 이 순서로 SQL 을 만든다)
REPORT_META_COLUMNS = (
    "rcept_no", "corp_code", "corp_cls", "corp_name", "stock_code",
    "report_nm", "flr_nm", "rcept_dt", "rm",
)


def normalize_report_meta(raw: dict) -> tuple[tuple | None, list[str]]:
    """list.json 응답 1건 → (DB 튜플, 경고 목록).

    적재할 수 없는 건이면 (None, 경고) 를 돌려준다.

    주의: `rm` 은 유/코/채/넥/공/연/정/철 이 **조합되는 문자열**이다 ("유정" 등).
    절대 1글자로 자르지 않는다 — 잘라 저장하면 정정 이력('정' 포함 여부)을
    잃는다. 빈 문자열만 None 으로 바꾼다.
    """
    warn: list[str] = []

    rcept_no = clean(v = raw.get("rcept_no"))
    if not rcept_no or not RE_RCEPT_NO.match(string = rcept_no):
        return None, [f"rcept_no 형식 불가: {raw.get('rcept_no')!r} — 건너뜀"]

    corp_code = clean(v = raw.get("corp_code"))
    if not corp_code or not RE_CORP_CODE.match(string = corp_code):
        return None, [f"{rcept_no}: corp_code 형식 불가 {raw.get('corp_code')!r} — 건너뜀"]

    corp_name = clean(v = raw.get("corp_name"))
    report_nm = clean(v = raw.get("report_nm"))
    if not corp_name or not report_nm:
        return None, [f"{rcept_no}: corp_name/report_nm 이 비어 있음 — 건너뜀"]

    rcept_dt = to_date(v = raw.get("rcept_dt"))
    if rcept_dt is None:
        return None, [f"{rcept_no}: rcept_dt={raw.get('rcept_dt')!r} 날짜 아님 — 건너뜀"]

    corp_cls = clean(v = raw.get("corp_cls"))
    if corp_cls and corp_cls not in CORP_CLS:
        warn.append(f"{rcept_no}: corp_cls={corp_cls!r} 범위 밖 → NULL")
        corp_cls = None

    stock_code = clean(v = raw.get("stock_code"))
    if stock_code and not RE_STOCK_CODE.match(string = stock_code):
        warn.append(f"{rcept_no}: stock_code={stock_code!r} 6자리 아님 → NULL")
        stock_code = None

    row = (
        rcept_no, corp_code, corp_cls, corp_name, stock_code,
        report_nm, clean(v = raw.get("flr_nm")), rcept_dt, clean(v = raw.get("rm")),
    )
    assert len(row) == len(REPORT_META_COLUMNS), "REPORT_META_COLUMNS 와 길이 불일치"
    return row, warn


# ─────────────────────────────────────────────────────────────────────────────
#  document.xml → dart.report_origin
# ─────────────────────────────────────────────────────────────────────────────

# dart.report_origin 적재 컬럼 순서 (db/sql.py 의 REPORT_ORIGIN_UPSERT 와 일치)
REPORT_ORIGIN_COLUMNS = ("rcept_no", "rcept_dt", "report_nm", "file_cts")


def normalize_report_origin(report: dict) -> tuple[tuple | None, list[str]]:
    """dart.datas.get_report() 결과 → (DB 튜플, 경고 목록)."""
    rcept_no = clean(v = report.get("rcept_no"))
    if not rcept_no or not RE_RCEPT_NO.match(string = rcept_no):
        return None, [f"rcept_no 형식 불가: {report.get('rcept_no')!r} — 건너뜀"]

    rcept_dt = to_date(v = report.get("rcept_dt"))
    report_nm = clean(v = report.get("report_nm"))
    file_cts = report.get("file_cts") or ""
    if rcept_dt is None or not report_nm:
        return None, [f"{rcept_no}: rcept_dt/report_nm 이 비어 있음 — 건너뜀"]
    if not file_cts.strip():
        return None, [f"{rcept_no}: 원문이 비어 있음 — 건너뜀"]

    row = (rcept_no, rcept_dt, report_nm, file_cts)
    assert len(row) == len(REPORT_ORIGIN_COLUMNS), "REPORT_ORIGIN_COLUMNS 와 길이 불일치"
    return row, []


# ─────────────────────────────────────────────────────────────────────────────
#  corpCode.xml → dart.corp_list
# ─────────────────────────────────────────────────────────────────────────────

# dart.corp_list 적재 컬럼 순서 (db/sql.py 의 corp_list 구문들과 일치)
CORP_LIST_COLUMNS = ("corp_code", "corp_name", "stock_code", "modify_date")


def normalize_corp(raw: dict) -> tuple[tuple | None, list[str]]:
    """corpCode.xml 항목 1건 → (DB 튜플, 경고 목록).

    비상장사도 전부 통과시킨다 — stock_code 가 없거나 형식이 어긋나면
    NULL 로 낮출 뿐, 행 자체는 살린다 (corp_list 의 목적이 전체 매핑이므로).
    """
    warn: list[str] = []

    corp_code = clean(v = raw.get("corp_code"))
    if not corp_code or not RE_CORP_CODE.match(string = corp_code):
        return None, [f"corp_code 형식 불가: {raw.get('corp_code')!r} — 건너뜀"]

    corp_name = clean(v = raw.get("corp_name"))
    if not corp_name:
        return None, [f"{corp_code}: corp_name 이 비어 있음 — 건너뜀"]

    stock_code = clean(v = raw.get("stock_code"))
    if stock_code and not RE_STOCK_CODE.match(string = stock_code):
        warn.append(f"{corp_code}: stock_code={stock_code!r} 6자리 아님 → NULL")
        stock_code = None

    row = (corp_code, corp_name, stock_code, to_date(v = raw.get("modify_date")))
    assert len(row) == len(CORP_LIST_COLUMNS), "CORP_LIST_COLUMNS 와 길이 불일치"
    return row, warn


# ─────────────────────────────────────────────────────────────────────────────
#  fnlttSinglAcntAll.json → dart.fin_stmt
# ─────────────────────────────────────────────────────────────────────────────

REPRT_CODES = {"11011", "11012", "11013", "11014"}
FS_DIVS = {"OFS", "CFS"}
SJ_DIVS = {"BS", "IS", "CIS", "CF", "SCE"}

# dart.fin_stmt 적재 컬럼 순서 (db/sql.py 의 FIN_STMT_UPSERT 가 이 순서로 SQL 을 만든다)
# 앞 8개가 복합 PK — normalize_fin_stmt 가 만드는 튜플과 반드시 일치해야 한다.
FIN_STMT_COLUMNS = (
    "corp_code", "bsns_year", "reprt_code", "fs_div",
    "sj_div", "account_id", "account_nm", "account_detail",
    "rcept_no", "sj_nm",
    "thstrm_nm", "thstrm_amount", "thstrm_add_amount",
    "frmtrm_nm", "frmtrm_amount", "frmtrm_q_nm", "frmtrm_q_amount", "frmtrm_add_amount",
    "bfefrmtrm_nm", "bfefrmtrm_amount",
    "ord", "currency",
)


def to_amount(v):
    """API 금액 문자열 → Decimal. 쉼표를 제거하고, 빈 값·'-' 는 None.

    float 이 아니라 Decimal 인 이유: 조 단위 금액을 합산·검증할 때
    이진 부동소수점 오차가 끼면 안 된다. psycopg2 가 numeric 으로 그대로 보낸다.
    """
    import decimal
    s = clean(v = v)
    if s is None:
        return None
    s = s.replace(",", "").replace(" ", "")
    try:
        return decimal.Decimal(s)
    except decimal.InvalidOperation:
        return None


def normalize_fin_stmt(raw: dict) -> tuple[tuple | None, list[str]]:
    """fnlttSinglAcntAll 응답 1행 → (DB 튜플, 경고 목록).

    raw 에는 dart.datas.get_stmts 가 태깅한 fs_div 가 들어 있어야 한다
    (응답 자체에는 없다 — 없으면 개별/연결이 키 충돌한다).

    account_detail 은 빈값→NULL 공통 규칙의 예외다: PK 일부라 NULL 불가이고
    응답의 '-'(구분 없음)는 유효한 값이라 그대로 둔다. 아예 없으면 '-' 로 채운다.
    """
    warn: list[str] = []

    corp_code = clean(v = raw.get("corp_code"))
    rcept_no = clean(v = raw.get("rcept_no"))
    if not corp_code or not RE_CORP_CODE.match(string = corp_code):
        return None, [f"corp_code 형식 불가: {raw.get('corp_code')!r} — 건너뜀"]
    if not rcept_no or not RE_RCEPT_NO.match(string = rcept_no):
        return None, [f"{corp_code}: rcept_no 형식 불가 {raw.get('rcept_no')!r} — 건너뜀"]

    try:
        bsns_year = int(str(raw.get("bsns_year", "")).strip())
    except ValueError:
        return None, [f"{rcept_no}: bsns_year={raw.get('bsns_year')!r} 숫자 아님 — 건너뜀"]

    reprt_code = clean(v = raw.get("reprt_code"))
    fs_div = clean(v = raw.get("fs_div"))
    sj_div = clean(v = raw.get("sj_div"))
    if reprt_code not in REPRT_CODES or fs_div not in FS_DIVS:
        return None, [f"{rcept_no}: reprt_code/fs_div 범위 밖 "
                      f"({reprt_code!r}/{fs_div!r}) — 건너뜀"]
    if sj_div not in SJ_DIVS:
        # CHECK 위반으로 배치 전체가 죽는 것을 막는다. 새 구분값이 나타나면
        # 경고로 보이므로 스키마 CHECK 와 여기 SJ_DIVS 를 함께 늘린다.
        return None, [f"{rcept_no}: sj_div={sj_div!r} 미지의 값 — 건너뜀"]

    account_id = clean(v = raw.get("account_id"))
    account_nm = clean(v = raw.get("account_nm"))
    if not account_id or not account_nm:
        return None, [f"{rcept_no}: account_id/account_nm 비어 있음 — 건너뜀"]

    account_detail = str(raw.get("account_detail") or "").strip() or "-"

    try:
        ord_ = int(str(raw.get("ord", "")).strip())
    except ValueError:
        # ord 는 PK 9/9 라 없으면 적재 불가. 같은 이름·detail 의 줄이 여러 위치에
        # 실존해서(00109693 실측) ord 없인 행을 구분할 수 없다.
        return None, [f"{rcept_no}: ord={raw.get('ord')!r} 숫자 아님 — 건너뜀"]

    row = (
        corp_code, bsns_year, reprt_code, fs_div,
        sj_div, account_id, account_nm, account_detail,
        rcept_no, clean(v = raw.get("sj_nm")),
        clean(v = raw.get("thstrm_nm")), to_amount(v = raw.get("thstrm_amount")),
        to_amount(v = raw.get("thstrm_add_amount")),
        clean(v = raw.get("frmtrm_nm")), to_amount(v = raw.get("frmtrm_amount")),
        clean(v = raw.get("frmtrm_q_nm")), to_amount(v = raw.get("frmtrm_q_amount")),
        to_amount(v = raw.get("frmtrm_add_amount")),
        clean(v = raw.get("bfefrmtrm_nm")), to_amount(v = raw.get("bfefrmtrm_amount")),
        ord_, clean(v = raw.get("currency")),
    )
    assert len(row) == len(FIN_STMT_COLUMNS), "FIN_STMT_COLUMNS 와 길이 불일치"
    return row, warn

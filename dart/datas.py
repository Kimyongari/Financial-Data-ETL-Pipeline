"""엔드포인트별 조회·파싱.

    corpCode.xml    전체 고유번호 → 상장사 목록 (fetch_corp_list / listed_only)
    list.json       회사별 공시 목록 (get_reports)
    document.xml    공시 원문 ZIP → 본문+첨부 텍스트 (get_report)

corpCode.xml 이 먼저인 이유: company.json / list.json 은 corp_code 를 하나씩
받는 엔드포인트라 무엇을 조회할지 목록이 먼저 필요하고, 그 유일한 출처가
corpCode.xml(전체 약 10만 건)이다. stock_code 가 있는 것이 상장사다.
"""
from __future__ import annotations

import io
import logging
import re
import zipfile

from lxml import etree

from .client import DartClient, DartError
from .normalize import RE_STOCK_CODE, clean

log = logging.getLogger(__name__)


def fetch_corp_list(client: DartClient) -> list[dict]:
    """corpCode.xml 전체를 파싱해 dict 목록으로 돌려준다."""
    path = "corpCode.xml"
    blob = client.call_bytes(path = path)

    with zipfile.ZipFile(file = io.BytesIO(initial_bytes = blob)) as z:
        names = z.namelist()
        target = next((n for n in names if n.lower().endswith(".xml")), None)
        if target is None:
            raise RuntimeError(f"ZIP 안에 XML 이 없다: {names}")
        xml = z.read(target)

    log.info("corpCode.xml 수신 — zip %.1fMB → xml %.1fMB",
             len(blob) / 1e6, len(xml) / 1e6)

    # recover=True: DART XML 은 비이스케이프 문자가 섞여 표준 파서가 깨지는 일이 있다
    root = etree.fromstring(text = xml, parser = etree.XMLParser(recover = True, huge_tree = True))

    out: list[dict] = []
    for el in root.iter("list"):
        out.append({
            "corp_code": clean(el.findtext("corp_code")),
            "corp_name": clean(el.findtext("corp_name")),
            "stock_code": clean(el.findtext("stock_code")),
            "modify_date": clean(el.findtext("modify_date")),
        })
    log.info("고유번호 총 %s건 파싱", f"{len(out):,}")
    return out


def listed_only(corps: list[dict]) -> list[dict]:
    """상장사만 남긴다 — stock_code 가 6자리 숫자인 건.

    OpenDART 는 비상장 법인의 stock_code 를 공백으로 채워 보내므로
    strip 후 판정해야 한다. 드물게 6자리가 아닌 값도 섞여 있어 형식까지 본다.
    """
    listed, malformed = [], 0
    for c in corps:
        sc = c.get("stock_code")
        if not sc:
            continue
        if RE_STOCK_CODE.match(string = sc):
            listed.append(c)
        else:
            malformed += 1

    if malformed:
        log.warning("stock_code 가 6자리 숫자가 아닌 건 %d개 제외", malformed)
    log.info("상장사 %s건 (전체 %s건 중 %.1f%%)",
             f"{len(listed):,}", f"{len(corps):,}", 100 * len(listed) / max(len(corps), 1))
    return listed


def chunked(items: list, size: int) -> list[list]:
    """Airflow 동적 태스크 매핑에 넘길 균등 배치로 자른다."""
    return [items[i:i + size] for i in range(0, len(items), size)]

def get_reports_meta(client: DartClient, corp_code: str, bgn_de: str = '20200101') -> list[dict]:
    path = "list.json"
    params = {
        'corp_code': corp_code,
        'bgn_de': bgn_de,
        'pblntf_ty': 'A',
        'page_no': '1',
        'page_count': '100'
    }
    response = client.call_json(path=path, **params)
    total_reports = response.get('list', [])
    if response.get("total_page",1) != 1:
        for idx in range(2, response["total_page"] + 1):
            params['page_no'] = str(idx)
            response = client.call_json(path=path, **params)
            reports = response.get("list", [])
            total_reports.extend(reports)

    # 첫번째 페이지를 조회하고 두번째 페이지를 조회할 때 새 공시가 들어오면 정합성에 문제가 생김
    # DB의 INSERT문에 같은 rcept_no가 두번 들어오는 경우 오류가 발생할 여지가 있어 중복제거 후 Return
    seen: set = set()
    unique_reports = []
    for report in total_reports:
        rcept_no = report.get("rcept_no")
        if rcept_no in seen:
            continue
        seen.add(rcept_no)
        unique_reports.append(report)
    return unique_reports

# 원문 zip 안의 xml 은 본문({rcept_no}.xml)과 첨부({rcept_no}_00760.xml 감사보고서,
# _00761 연결감사보고서 …)로 나뉘고, zip 안 순서는 정해져 있지 않다. 첫 파일만 쓰면
# 사업보고서의 44% 가 본문 대신 감사보고서 하나만 남아 연결·별도 중 한 기준이 통째로
# 빠졌다 (2026-12 실측). 그래서 본문 → 첨부(파일명 순)로 모두 이어 붙인다.
_XML_DECL = re.compile(r"^\ufeff?\s*<\?xml[^>]*\?>\s*")


def _decode(raw: bytes) -> str:
    """선언을 믿지 않고 순서대로 시도한다. 파일마다 인코딩이 다를 수 있다."""
    for enc in ("utf-8", "euc-kr", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors = "replace")   # 마지막 수단


def _part_order(name: str, rcept_no: str) -> tuple[bool, str]:
    """본문(파일명이 접수번호 그대로)이 먼저, 첨부는 파일명 순."""
    stem = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return (stem != rcept_no, stem)


def read_document_zip(blob: bytes, rcept_no: str) -> str:
    """document.xml zip → 본문과 첨부 xml 을 모두 이어 붙인 텍스트.

    둘째 파일부터는 XML 선언을 떼어 문서 중간에 선언이 끼지 않게 한다. 각 파일의
    <DOCUMENT> 루트는 그대로 두므로 제목(<TITLE>)·표(<TABLE>) 위치로 영역을 찾는
    소비자(derived.extract)는 파일 경계를 넘지 않고 그대로 동작한다.
    """
    with zipfile.ZipFile(file = io.BytesIO(initial_bytes = blob)) as z:
        names = sorted((n for n in z.namelist() if n.lower().endswith(".xml")),
                       key = lambda n: _part_order(n, rcept_no))
        if not names:
            raise DartError(f"{rcept_no}: 원문 zip 에 xml 이 없음 ({z.namelist()[:5]})")
        parts = [_decode(z.read(n)) for n in names]
    return "\n".join([parts[0]] + [_XML_DECL.sub("", p, count = 1) for p in parts[1:]])


def get_report(client: DartClient, report_meta: dict) -> dict:
    rcept_no = report_meta.get("rcept_no", "")
    blob = client.call_bytes(path = "document.xml", rcept_no = rcept_no)
    return {
        "rcept_no": rcept_no,
        "rcept_dt": report_meta.get("rcept_dt", ""),
        "report_nm": report_meta.get("report_nm", ""),
        "file_cts": read_document_zip(blob = blob, rcept_no = rcept_no),
    }


def get_stmts(client: DartClient, corp_code: str, begin_year: int = 2020,
              end_year: int = None, corp_name: str = "") -> list[dict]:
    """회사 하나의 (연도 × 개별/연결 × 4보고서) 조합을 전부 조회한다.

    로그는 조합마다가 아니라 **회사당 한 줄 요약**으로 남긴다 — 조합별로 찍으면
    회사 하나에 최대 56줄이 쏟아져 정작 중요한 줄이 묻힌다. "조회 없음"은
    비정상이 아니라 흔한 상태(연결 없는 회사, 아직 안 나온 분기)라 WARNING 이
    아니라 요약 INFO 로 남긴다.
    """
    path = 'fnlttSinglAcntAll.json'
    if not end_year:
        from datetime import datetime
        end_year = datetime.now().year
    target_years = [i for i in range(begin_year, end_year + 1)]
    fs_divs = ["OFS", "CFS"]
    reprt_codes = ["11013", "11012", "11014", "11011"]
    name_mapping = {
        '11013' : '1분기',
        '11012' : '반기',
        '11014' : '3분기',
        '11011' : '사업',
        'OFS' : '개별',
        'CFS' : '연결'
    }
    label = f"{corp_name}({corp_code})" if corp_name else corp_code
    stmts = []
    missing: list[str] = []

    for target_year in target_years:
        for fs_div in fs_divs:
            for reprt_code in reprt_codes:
                params = {
                    'corp_code' : corp_code,
                    'bsns_year' : target_year,
                    'reprt_code' : reprt_code,
                    'fs_div' : fs_div,
                }
                response = client.call_json(path=path, **params)
                rows = response.get('list', [])
                if rows:
                    for row in rows:
                        row['fs_div'] = fs_div
                else:
                    missing.append(f"{target_year} {name_mapping[reprt_code]}"
                                   f"·{name_mapping[fs_div]}")
                stmts.extend(rows)

    total = len(target_years) * len(fs_divs) * len(reprt_codes)
    if missing:
        # 몇 개 안 되면 어떤 조합인지 그대로, 많으면 개수만
        detail = ", ".join(missing) if len(missing) <= 6 \
            else f"{len(missing)}개 조합 (예: {', '.join(missing[:3])} …)"
        log.info("%s — 조회 없음: %s", label, detail)
    log.info("%s — %d~%d년 재무제표 %s행 수집 (조합 %d개 중 데이터 %d개)",
             label, begin_year, end_year, f"{len(stmts):,}", total, total - len(missing))
    return stmts

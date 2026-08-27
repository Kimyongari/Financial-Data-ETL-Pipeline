"""공시 원문에서 감가상각이 실린 자산 주석 섹션만 잘라 LLM 입력으로 만든다.

처리 기준 (프로젝트 메일, 2026-08): 감가상각비는 1순위 현금흐름표(fca 경로),
없으면 원문의 유형자산(연결)·무형자산(연결) 주석 합산. 연결 우선. 출처 확인 가능.

버전 이력 — 정답 40건 대조 실측이 설계를 정했다. 바꾸기 전에 반드시 같은
대조를 돌리고, 회차 간 변동(밴드 ±4건)을 감안해 큰 차이만 믿을 것:
    v1  상각 키워드 표 전부(XML 그대로), 30k          → 27/40
    v2  ">텍스트<" 앵커 — 표 안 행 라벨 오인           → 9/40
    v3  P태그 제목 앵커 — 전제 오류(제목은 P가 아니라 TITLE 태그였다) → 12/40
    v4  표 점수순 재배열 — 문서 흐름 붕괴              → 21/40
    v5  배제 4종 + 45k — 잡음 증가                     → 16/40
    v6  v1 + 판관비 배제                               → 29·21/40 (평균 25)
    v7  v6 + 표를 파이프 텍스트로 변환 — 입력 17배 절감  → 25·25/40
    v8  TITLE 자산 소제목 타겟팅 + v7 변환 — 실전 대상에선 5.5%만 적중:
        대부분 문서는 TITLE 이 최상위 목차까지만 있다 (소제목 태깅은 소수파)
    v9  (현재·채택) 3단 폴백 사다리:
        ① 자산 소제목 TITLE 이 있으면 그 섹션 (v8 — 가장 정밀)
        ② 없으면 "연결재무제표 주석"(→재무제표 주석→주석) TITLE 로 주석
           영역만 잘라 그 안에서 표 스캔 — 어휘가 고정이라 LLM 선택 불필요,
           별도 파트·CF·판관비가 영역 밖으로 밀려난다
        ③ 주석 TITLE 도 없으면 전문 표 스캔 (v7)
        원문 XML 에 TITLE·SECTION 구조가 실재함을 확인(하림 156개) —
        Finsight 프로젝트의 "뷰어 목차에서 섹션 선택" 아이디어를 저장된
        원문에서 HTTP 없이 재현. 연결재무제표 주석 영역의 자산 소제목
        섹션만 잘라, 캡션 = 실제 TITLE (출처 기록도 진짜 제목이 된다)

⚠ 정답 40건 대조에서 v8류(20/40)가 v7(25/40)보다 낮게 나오는 것은 **평가 함정**이다:
정답(fca)은 CF 조정액인데, fca 보유 회사 원문엔 CF 표가 있어 v7 은 그걸 읽고
1.00 을 얻는다. 실전 대상(CF 에 상각 없음)의 원문엔 읽을 CF 가 없다.
실전 대상 20건 직접 비교(2026-08-26): 자산규모 게이트 통과 v7 11 vs v8 10 (동급),
두 방식 ±1% 상호일치 16/20. 동급 성능에서 출처·연결·단위 정보를 주는 v8 채택.
폴백: TITLE 이 없거나 자산 소제목을 못 찾으면 v7 방식(전문 표 스캔)으로.
"""
from __future__ import annotations

import re

from lxml import etree

_TABLE_RE = re.compile(r"<TABLE[^>]*>.*?</TABLE>", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<TITLE[^>]*>(.*?)</TITLE>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")

_DA_KW = ("감가상각", "상각비", "상각액", "상각누계")
_ASSET_KW = ("유형자산", "무형자산", "사용권자산", "투자부동산")
_EXCLUDE_KW = ("판매비와관리비", "판매비와 관리비")

# 자산 주석 소제목 — "14. 유형자산(연결)", "2-10. 무형자산" 등. 완전 일치라
# "유형자산의 취득" 같은 건 안 잡힌다 (TITLE 만 보므로 표 셀 오염도 없다)
_ASSET_TITLE = re.compile(
    r"^\s*(?:[0-9IVXivx\-.()]+\s*)*"
    r"(유형자산|무형자산|사용권자산|투자부동산)"
    r"\s*(\(\s*연결\s*\))?\s*$"
)

MAX_CHARS = 9_000


def _table_to_text(block: str) -> str:
    """XML 표 → 파이프 구분 텍스트. 마크업이 내용보다 많은 입력을 압축한다."""
    try:
        root = etree.fromstring(block.encode(), parser = etree.XMLParser(recover = True))
    except Exception:
        return _TAG_RE.sub(" ", block)
    lines = []
    for tr in root.iter("TR", "tr"):
        cells = [" ".join("".join(td.itertext()).split())
                 for td in tr.iter("TD", "TH", "TE", "td", "th", "te")]
        if any(cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines)


def _titles(file_cts: str) -> list[tuple[int, str]]:
    return [(m.start(), re.sub(r"\s+", " ", _TAG_RE.sub("", m.group(1))).strip())
            for m in _TITLE_RE.finditer(file_cts)]


def _unit_hint(section: str) -> str:
    m = re.search(r">\s*\(\s*단위\s*[::]\s*([^<>)]{1,10})\)", section)
    return m.group(1).strip() if m else ""


def da_note_sections(file_cts: str, max_chars: int = MAX_CHARS) -> dict | None:
    """자산 주석 섹션의 표를 텍스트로 변환해 담는다.

    반환: {"text": LLM 입력, "titles": 출처 TITLE 들, "fs_div": 'CFS'|'OFS'|None}
    """
    titles = _titles(file_cts)

    # 연결재무제표 주석 영역 — 이 안의 소제목이면 연결(CFS)로 확정
    cons_start = next((p for p, t in titles if "연결재무제표" in t and "주석" in t), None)
    cons_end = next((p for p, t in titles
                     if cons_start is not None and p > cons_start
                     and "재무제표" in t and "연결" not in t), len(file_cts))

    # 자산 소제목 수집 — (연결) 접미 또는 연결주석 영역 안이면 CFS
    anchors: list[tuple[int, str, bool]] = []
    for i, (pos, t) in enumerate(titles):
        m = _ASSET_TITLE.match(t)
        if not m:
            continue
        is_cons = bool(m.group(2)) or (cons_start is not None and cons_start <= pos < cons_end)
        anchors.append((i, t, is_cons))

    cons_anchors = [a for a in anchors if a[2]]
    use = cons_anchors if cons_anchors else anchors     # 연결이 있으면 연결만 (메일 기준)
    fs_div = "CFS" if cons_anchors else ("OFS" if anchors else None)

    picked: list[str] = []
    used_titles: list[str] = []
    total = 0
    for i, title, _c in use:
        start = titles[i][0]
        end = titles[i + 1][0] if i + 1 < len(titles) else len(file_cts)
        section = file_cts[start:end]
        unit = _unit_hint(section)
        tables = [m.group(0) for m in _TABLE_RE.finditer(section)
                  if any(k in m.group(0) for k in _DA_KW)
                  and not any(k in m.group(0) for k in _EXCLUDE_KW)]
        if not tables:
            continue
        head = f"[섹션: {title}" + (f" · 단위: {unit}" if unit else "") + "]"
        body = "\n\n".join(_table_to_text(t) for t in tables)
        picked.append(head + "\n" + body)
        used_titles.append(title)
        total += len(picked[-1])
        if total >= max_chars:
            break

    if picked:
        return {"text": "\n\n".join(picked)[:max_chars],
                "titles": used_titles[:8], "fs_div": fs_div}

    # ② 자산 소제목이 없으면 — 주석 영역으로 스코핑해 그 안에서 표 스캔.
    #    선택 어휘가 고정(연결재무제표 주석 → 재무제표 주석 → 주석)이라 결정적이다.
    region, region_title, region_fs = None, None, None
    for pat, fs in ((lambda t: "연결" in t and "주석" in t, "CFS"),
                    (lambda t: "재무제표" in t and "주석" in t, "OFS"),
                    (lambda t: t.replace(" ", "") == "주석", "OFS")):
        hit = next(((i, t) for i, (pos, t) in enumerate(titles) if pat(t)), None)
        if hit:
            i, region_title = hit
            start = titles[i][0]
            # 영역 끝 = 이후 처음 나오는 '연결 아닌 재무제표류' 최상위 제목 (별도 파트 시작)
            end = next((pos for pos, t in titles[i + 1:]
                        if "재무제표" in t and "연결" not in t), len(file_cts))
            region = file_cts[start:end]
            region_fs = fs if fs == "OFS" or "연결" in region_title else None
            region_fs = "CFS" if "연결" in region_title else fs
            break
    def _scan(target: str) -> list[str]:
        out, total = [], 0
        for m in _TABLE_RE.finditer(target):
            block = m.group(0)
            if not any(k in block for k in _DA_KW):
                continue
            if not any(k in block for k in _ASSET_KW):
                continue
            if any(k in block for k in _EXCLUDE_KW):
                continue
            out.append("[표]\n" + _table_to_text(block))
            total += len(out[-1])
            if total >= max_chars:
                break
        return out

    # ② 주석 영역 안에서 먼저 찾고, ③ 없으면 전문으로 내려간다 —
    #    분기보고서 등은 주석이 간략해 변동표가 영역 밖(요약재무 등)에만 있기도 하다
    if region:
        out = _scan(region)
        if out:
            return {"text": "\n\n".join(out)[:max_chars],
                    "titles": [f"(주석 영역 스캔: {region_title})"], "fs_div": region_fs}
    out = _scan(file_cts)
    if not out:
        return None
    return {"text": "\n\n".join(out)[:max_chars],
            "titles": ["(전문 스캔)"], "fs_div": None}

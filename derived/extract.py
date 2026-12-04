"""공시 원문에서 감가상각이 실린 주석 표만 잘라 LLM 입력으로 만든다.

처리 기준 (프로젝트 메일, 2026-08): 감가상각비는 1순위 현금흐름표(fca 경로),
없으면 원문의 유형자산·무형자산 주석 합산. 출처 확인 가능.

원문 구조 (2026-12 실측, 표본 300건):
    III. 재무에 관한 사항
      2. 연결재무제표 / 3. 연결재무제표 주석      ← 연결(CFS)
      4. 재무제표     / 5. 재무제표 주석          ← 별도(OFS)
      6. 배당에 관한 사항 ...
    * 91% 가 연결 주석과 별도 주석을 함께 싣는다. calc_metrics 도 기준별로 행이
      따로 있으므로 **기준마다 따로** 잘라 따로 추출해야 한다.
    * 자회사가 없는 회사도 "3. 연결재무제표 주석" 제목은 있고 본문은 "해당사항 없음"
      한 줄이다. 이런 빈 영역은 없는 것으로 본다.
    * "(단위 : 천원)" 은 표 안이 아니라 표 바로 앞 문단에 있다 (270/292건).
      표마다 앞쪽에서 단위를 찾아 헤더에 붙인다.
    * 변동표는 당기 표와 전기 표가 따로 있고, 표 바로 앞에 "② 전기", "(전기)",
      "전기 중" 같은 꼬리표가 붙는다. 전기 표는 뺀다 (당기 표가 하나도 없으면 둔다).
    * 주석 안의 소제목(TITLE)은 소수 문서만 있다. 있으면 자산 소제목 섹션만 읽고,
      없으면 주석 영역 안에서 감가상각·자산 단어가 함께 든 표를 고른다.

버전 이력 — 정답 40건 대조 실측이 설계를 정했다 (v1~v8 은 git 이력 참고):
    v9   3단 폴백 (자산 소제목 → 주석 영역 → 전문). 보고서당 한 기준(연결 우선)만,
         단위는 소제목 경로에서만 전달. 빈 연결 주석에 걸려 전문 스캔으로 떨어짐.
    v10  (현재) 기준별 추출 · 빈 영역 건너뛰기 · 표마다 단위와 표 앞 문장 ·
         자산 단어를 표 앞 문장에서도 찾음(변동표가 빠지던 문제) · 전기 표 제외 ·
         소제목에 리스/결합 제목 허용 · 입력 상한 14,000자.
"""
from __future__ import annotations

import re

from lxml import etree

_TABLE_RE = re.compile(r"<TABLE[^>]*>.*?</TABLE>", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<TITLE[^>]*>(.*?)</TITLE>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
# 원문은 본문 + 첨부 감사보고서 xml 을 이어 붙인 것이다 (dart.datas.read_document_zip).
# 파일마다 <DOCUMENT> 루트가 하나씩이라 이것이 파일 경계다.
_DOC_START = re.compile(r"<DOCUMENT[\s>]")

_DA_KW = ("감가상각", "상각비", "상각액", "상각누계")
_ASSET_KW = ("유형자산", "무형자산", "사용권자산", "투자부동산")
_EXCLUDE_KW = ("판매비와관리비", "판매비와 관리비")

# 자산 주석 소제목 — "14. 유형자산(연결)", "2-10. 무형자산 및 영업권", "15. 리스".
# 사용권자산 상각은 "리스" 주석에 있는 경우가 많아 함께 받는다.
_ASSET_TITLE = re.compile(
    r"^\s*(?:[0-9IVXivx\-.()]+\s*)*"
    r"(유형자산|무형자산|사용권자산|투자부동산|리스(?!크))"
    r"[가-힣\s및과와ㆍ·,]{0,20}(\(\s*(연결|별도)\s*\))?\s*$"
)

# 주석 영역의 끝 — 다음 최상위 제목
_REGION_END = re.compile(
    r"^\s*(?:[IVXⅠ-Ⅹ]+\.|"
    r"\d+\.\s*(?:연결\s*)?재무\s*제표(?:\s*주석)?\s*$|"
    r"\d+\.\s*(?:배당|기타\s*재무|증권의\s*발행))"
)

_CONS_HEAD = re.compile(r"(와|과)\s*그\s*종속|연결회사|연결실체")

_UNIT_RE = re.compile(r"단위\s*[::]?\s*(천\s*원|백만\s*원|원)")
_UNIT_PHRASE = re.compile(r"[\(\[]?\s*단위\s*[::]?\s*(?:천\s*원|백만\s*원|원)\s*[\)\]]?")
# 표 바로 앞이 전기 꼬리표로 끝나는가 ("② 전기", "(전기)", "<전기말>", "전기 중")
_PREV_LABEL = re.compile(
    r"(?:^|[\s\(<\[《〈①-⑳\d.)])전\s*기\s*(?:말|중|분)?\s*[\)>\]》〉]?\s*[::]?\s*$"
)

MAX_CHARS = 14_000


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


def _plain(xml: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", xml)).strip()


def _norm_unit(u: str) -> str:
    return u.replace(" ", "")


def table_unit(file_cts: str, start: int, block: str) -> str | None:
    """표 바로 앞(800자) 또는 표 첫머리에서 금액 단위를 찾는다. 가장 가까운 것."""
    found = _UNIT_RE.findall(_plain(file_cts[max(0, start - 800):start]))
    if found:
        return _norm_unit(found[-1])
    found = _UNIT_RE.findall(_plain(block[:600]))
    return _norm_unit(found[0]) if found else None


def _text_before(file_cts: str, start: int) -> str:
    """표 바로 앞 문단 텍스트 (단위 표기 제외). 앞 표나 제목 뒤부터만 — 다른 표 내용이 섞이지 않게."""
    window = file_cts[max(0, start - 1200):start]
    # 단위만 든 작은 표("(단위 : 천원)")는 문단으로 친다 — 원문은 단위를 따로 표로 둔다
    window = _TABLE_RE.sub(lambda m: " " if len(_UNIT_PHRASE.sub("", _plain(m.group(0)))) < 15
                           else m.group(0), window)
    cut = max(window.rfind("</TABLE>"), window.rfind("</table>"), window.rfind("</TITLE>"))
    if cut >= 0:
        window = window[cut + 8:]
    return _UNIT_PHRASE.sub(" ", _plain(window)).strip()


def table_caption(file_cts: str, start: int) -> str:
    """표 앞 문장의 끝 60자 — "(2) 유형자산의 변동내역" 같은 표 제목."""
    return _text_before(file_cts, start)[-60:].strip()


def _is_prev_table(file_cts: str, start: int) -> bool:
    return bool(_PREV_LABEL.search(_text_before(file_cts, start)))


def _has_da_table(body: str) -> bool:
    return any(any(k in m.group(0) for k in _DA_KW) for m in _TABLE_RE.finditer(body))


def note_regions(file_cts: str, titles: list[tuple[int, str]] | None = None) -> dict:
    """{'CFS': (start, end, 제목), 'OFS': (...)} — 감가상각 표가 있는 주석 영역만.

    본문(III. 재무에 관한 사항)의 연결·별도 주석을 먼저 쓴다. 본문에 둘 다 없으면
    첨부 감사보고서의 "주석"을 쓰고, 기준은 머리말("○○와 그 종속기업")로 가린다.
    """
    titles = titles if titles is not None else _titles(file_cts)
    # 영역과 머리말은 자기 파일을 넘지 않는다 — 본문 마지막 주석이 뒤에 붙은 감사보고서까지
    # 번지거나, 별도 감사보고서 머리말이 다음 연결감사보고서의 "그 종속기업"을 읽지 않게
    bounds = [m.start() for m in _DOC_START.finditer(file_cts)][1:] + [len(file_cts)]
    body: dict[str, tuple[int, int, str]] = {}
    attached: dict[str, tuple[int, int, str]] = {}
    for i, (pos, t) in enumerate(titles):
        compact = t.replace(" ", "")
        if "주석" not in compact:
            continue
        doc_end = next(b for b in bounds if b > pos)
        if "연결재무제표" in compact or "재무제표" in compact:
            fs, into = ("CFS" if "연결재무제표" in compact else "OFS"), body
            end = next((p for p, tt in titles[i + 1:] if _REGION_END.match(tt)), len(file_cts))
        elif re.sub(r"^[0-9IVX\-.]+", "", compact) == "주석":
            head = _plain(file_cts[pos:min(pos + 1500, doc_end)])[:500]
            fs, into = ("CFS" if _CONS_HEAD.search(head) else "OFS"), attached
            end = titles[i + 1][0] if i + 1 < len(titles) else len(file_cts)
            t = f"(첨부 감사보고서) {t}"
        else:
            continue
        if fs in into:
            continue
        end = min(end, doc_end)
        if _has_da_table(file_cts[pos:end]):      # "해당사항 없음" 같은 빈 영역은 건너뛴다
            into[fs] = (pos, end, t)
    return body or attached


def _pick_tables(file_cts: str, spans: list[tuple[int, int, str]], need_asset_kw: bool,
                 max_chars: int) -> tuple[list[str], list[str], set[str]]:
    """구간들에서 감가상각 표를 골라 [헤더 + 표 텍스트] 목록으로 만든다."""
    cands = []   # (헤더 제목, 표 시작, 표 XML, 전기 여부)
    for start, end, title in spans:
        for m in _TABLE_RE.finditer(file_cts, start, end):
            block = m.group(0)
            if not any(k in block for k in _DA_KW):
                continue
            # 변동표는 표 안에 "유형자산"이 없고 표 앞 문단에만 있는 경우가 많다
            # ("(2) 유형자산의 변동내역" + 토지|건물|기계장치 열) — 앞 문단까지 본다
            if need_asset_kw and not any(k in block or k in table_caption(file_cts, m.start())
                                         for k in _ASSET_KW):
                continue
            if any(k in block for k in _EXCLUDE_KW):
                continue
            cands.append((title, m.start(), block, _is_prev_table(file_cts, m.start())))
    if any(not prev for *_, prev in cands):     # 당기 표가 있으면 전기 표는 뺀다
        cands = [c for c in cands if not c[3]]

    out, used, units, total = [], [], set(), 0
    for title, start, block, _prev in cands:
        unit = table_unit(file_cts, start, block)
        if unit:
            units.add(unit)
        caption = table_caption(file_cts, start)
        head = (f"[섹션: {title}" + (f" · 표 앞 문장: {caption}" if caption else "")
                + (f" · 단위: {unit}" if unit else "") + "]")
        out.append(head + "\n" + _table_to_text(block))
        if title not in used:
            used.append(title)
        total += len(out[-1]) + 2
        if total >= max_chars:
            break
    return out, used, units


def da_note_sections(file_cts: str, fs_div: str, max_chars: int = MAX_CHARS) -> dict | None:
    """요청한 기준(CFS/OFS)의 주석에서 감가상각 표를 잘라 LLM 입력으로 만든다.

    반환: {"text": LLM 입력, "titles": 출처 제목들, "fs_div": 'CFS'|'OFS'|None,
           "units": 표 헤더에 붙은 단위 집합}
    fs_div 가 None 이면 기준을 알 수 없는 입력(전문 스캔 등)이다 — 받는 쪽이
    그 보고서에 기준이 하나뿐인지 확인하고 써야 한다.
    요청한 기준의 주석이 없고 다른 기준 주석만 있으면 None.
    """
    titles = _titles(file_cts)
    regions = note_regions(file_cts, titles)

    if fs_div in regions:
        start, end, region_title = regions[fs_div]
        # ① 영역 안에 자산 소제목이 있으면 그 섹션들만
        anchors = [i for i, (p, t) in enumerate(titles) if start < p < end and _ASSET_TITLE.match(t)]
        spans = [(titles[i][0], titles[i + 1][0] if i + 1 < len(titles) else end, titles[i][1])
                 for i in anchors]
        out, used, units = _pick_tables(file_cts, spans, need_asset_kw = False, max_chars = max_chars)
        # ② 없으면 영역 전체에서 감가상각·자산 단어가 함께 든 표
        if not out:
            out, used, units = _pick_tables(file_cts, [(start, end, region_title)],
                                            need_asset_kw = True, max_chars = max_chars)
        if not out:
            return None
        return {"text": "\n\n".join(out)[:max_chars], "titles": used[:8],
                "fs_div": fs_div, "units": units}

    if regions:          # 다른 기준의 주석만 있다 — 이 기준은 원문에 없다
        return None

    # ③ 주석 제목이 하나도 없는 문서 — 전문에서 고른다 (기준 미상)
    title = "(전문 스캔)"
    out, _used, units = _pick_tables(file_cts, [(0, len(file_cts), title)],
                                     need_asset_kw = True, max_chars = max_chars)
    if not out:
        return None
    return {"text": "\n\n".join(out)[:max_chars], "titles": [title],
            "fs_div": None, "units": units}


def resolve_unit(llm_unit: str | None, header_units: set[str]) -> str | None:
    """최종 단위 — 원문 헤더가 모델 추측보다 우선한다.

    * 모델이 헤더에 있는 단위 중 하나를 골랐으면 그 값 (표마다 단위가 다를 때)
    * 헤더 단위가 하나뿐이면 모델이 뭐라 하든 헤더 값
    * 헤더 단위가 여럿인데 모델이 그 밖의 값을 말했거나, 헤더가 없으면 모델 값
    """
    if not header_units:
        return llm_unit
    if llm_unit in header_units:
        return llm_unit
    if len(header_units) == 1:
        return next(iter(header_units))
    return llm_unit

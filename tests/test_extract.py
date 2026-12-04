"""derived.extract — 원문에서 감가상각 주석 표를 기준별로 잘라내는 규칙."""
from derived import extract

_CHANGE_TABLE = """<TABLE><TR><TD>구분</TD><TD>기초</TD><TD>취득</TD><TD>감가상각</TD><TD>기말</TD></TR>
<TR><TD>유형자산</TD><TD>{a}</TD><TD>10</TD><TD>({d})</TD><TD>90</TD></TR></TABLE>"""


def _doc(cons_note: str, sep_note: str) -> str:
    return f"""<DOCUMENT>
<TITLE>III. 재무에 관한 사항</TITLE><P>요약</P>
<TITLE>2. 연결재무제표</TITLE><P>표</P>
<TITLE>3. 연결재무제표 주석</TITLE>{cons_note}
<TITLE>4. 재무제표</TITLE><P>표</P>
<TITLE>5. 재무제표 주석</TITLE>{sep_note}
<TITLE>6. 배당에 관한 사항</TITLE><P>배당</P>
</DOCUMENT>"""


def test_연결과_별도를_따로_자른다():
    doc = _doc(
        cons_note = "<P>(단위 : 백만원)</P>" + _CHANGE_TABLE.format(a = 100, d = 7),
        sep_note = "<P>(단위 : 천원)</P>" + _CHANGE_TABLE.format(a = 200, d = 3),
    )
    cfs = extract.da_note_sections(doc, "CFS")
    ofs = extract.da_note_sections(doc, "OFS")
    assert cfs["fs_div"] == "CFS" and "(7)" in cfs["text"] and "(3)" not in cfs["text"]
    assert ofs["fs_div"] == "OFS" and "(3)" in ofs["text"] and "(7)" not in ofs["text"]
    assert cfs["units"] == {"백만원"}
    assert ofs["units"] == {"천원"}


def test_빈_연결주석이면_연결은_없고_별도는_읽는다():
    doc = _doc(cons_note = "<P>해당사항 없음</P>",
               sep_note = "<P>(단위: 원)</P>" + _CHANGE_TABLE.format(a = 1, d = 5))
    assert extract.da_note_sections(doc, "CFS") is None
    ofs = extract.da_note_sections(doc, "OFS")
    assert ofs["fs_div"] == "OFS" and ofs["units"] == {"원"}


def test_표_앞_단위를_헤더에_붙인다():
    doc = _doc(cons_note = "<P>유형자산 변동내역은 다음과 같습니다.</P><P>(단위 : 천원)</P>"
                           + _CHANGE_TABLE.format(a = 1, d = 2),
               sep_note = "")
    sec = extract.da_note_sections(doc, "CFS")
    assert "단위: 천원]" in sec["text"]


def test_당기표가_있으면_전기표는_뺀다():
    note = ("<P>① 당기</P><P>(단위: 천원)</P>" + _CHANGE_TABLE.format(a = 1, d = 11)
            + "<P>② 전기</P><P>(단위: 천원)</P>" + _CHANGE_TABLE.format(a = 1, d = 22))
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert "(11)" in sec["text"] and "(22)" not in sec["text"]


def test_당기_전기를_함께_설명하는_문장은_전기표로_보지_않는다():
    note = "<P>당기 및 전기 중 유형자산의 변동내역은 다음과 같습니다.</P>" + _CHANGE_TABLE.format(a = 1, d = 9)
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert "(9)" in sec["text"]


def test_전기표뿐이면_그대로_둔다():
    note = "<P>(전기)</P>" + _CHANGE_TABLE.format(a = 1, d = 4)
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert "(4)" in sec["text"]


def test_판관비_표는_뺀다():
    note = ("<TABLE><TR><TD>판매비와관리비</TD></TR><TR><TD>감가상각비</TD><TD>99</TD></TR></TABLE>"
            + _CHANGE_TABLE.format(a = 1, d = 6))
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert "99" not in sec["text"] and "(6)" in sec["text"]


def test_리스_소제목의_사용권자산_표도_읽는다():
    note = ("<TITLE>14. 유형자산</TITLE>" + _CHANGE_TABLE.format(a = 1, d = 5)
            + "<TITLE>15. 리스</TITLE><TABLE><TR><TD>사용권자산</TD><TD>감가상각비</TD><TD>8</TD></TR></TABLE>"
            + "<TITLE>16. 리스크 관리</TITLE><TABLE><TR><TD>감가상각</TD><TD>77</TD></TR></TABLE>")
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert "사용권자산" in sec["text"] and "77" not in sec["text"]


def test_첨부_감사보고서_주석은_머리말로_기준을_가린다():
    doc = ("<TITLE>독립된 감사인의 감사보고서</TITLE><P>의견</P>"
           "<TITLE>주석</TITLE><P>주식회사 가나와 그 종속기업</P>" + _CHANGE_TABLE.format(a = 1, d = 3)
           + "<TITLE>내부회계관리제도 감사 또는 검토의견</TITLE><P>끝</P>")
    assert extract.da_note_sections(doc, "CFS")["fs_div"] == "CFS"
    assert extract.da_note_sections(doc, "OFS") is None


def test_주석_제목이_없으면_전문을_훑고_기준은_모른다():
    doc = "<DOCUMENT><P>(단위: 천원)</P>" + _CHANGE_TABLE.format(a = 1, d = 3) + "</DOCUMENT>"
    sec = extract.da_note_sections(doc, "OFS")
    assert sec["fs_div"] is None and sec["titles"] == ["(전문 스캔)"]


class TestResolveUnit:
    def test_헤더_단위가_하나면_모델보다_우선(self):
        assert extract.resolve_unit("원", {"천원"}) == "천원"
        assert extract.resolve_unit(None, {"천원"}) == "천원"

    def test_모델이_헤더_단위_중_하나를_고르면_그대로(self):
        assert extract.resolve_unit("백만원", {"천원", "백만원"}) == "백만원"

    def test_헤더가_없으면_모델_값(self):
        assert extract.resolve_unit("원", set()) == "원"
        assert extract.resolve_unit(None, set()) is None


def test_단위만_든_작은_표_너머의_표_제목도_읽는다():
    note = ("<P>(2) 유형자산의 변동내역</P><TABLE><TR><TD>(단위 : 천원)</TD></TR></TABLE>"
            "<TABLE><TR><TD>구분</TD><TD>토지</TD><TD>건물</TD></TR>"
            "<TR><TD>감가상각</TD><TD>-</TD><TD>(5)</TD></TR></TABLE>")
    sec = extract.da_note_sections(_doc(note, ""), "CFS")
    assert sec is not None and "유형자산의 변동내역" in sec["text"] and sec["units"] == {"천원"}

"""dart.datas.read_document_zip — 원문 zip 의 본문·첨부 xml 을 모두 이어 붙이는 규칙과,
이어 붙인 문서를 derived.extract 가 그대로 읽는지.

2026-12 실측: zip 안 파일 순서는 정해져 있지 않아 첫 xml 만 쓰면 사업보고서의 44% 가
본문 대신 감사보고서(별도) 또는 연결감사보고서 하나만 남았다.
"""
from __future__ import annotations

import io
import zipfile

import pytest
from dart.client import DartError
from dart.datas import get_report, read_document_zip
from derived import extract

RCEPT = "20240319000294"
DECL = '<?xml version="1.0" encoding="utf-8"?>\r\n\r\n'

_TABLE = """<TABLE><TR><TD>구분</TD><TD>기초</TD><TD>취득</TD><TD>감가상각</TD><TD>기말</TD></TR>
<TR><TD>유형자산</TD><TD>100</TD><TD>10</TD><TD>({d})</TD><TD>90</TD></TR></TABLE>"""


def _xml(name: str, body: str) -> str:
    return (f'{DECL}<DOCUMENT xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">\n'
            f"<DOCUMENT-NAME>{name}</DOCUMENT-NAME>\n{body}\n</DOCUMENT>")


def _main(notes: bool = True) -> str:
    """사업보고서 본문 — 연결 주석 감가상각 7, 별도 주석 3."""
    if not notes:
        return _xml("사업보고서", "<TITLE>III. 재무에 관한 사항</TITLE><P>첨부 감사보고서 참조</P>"
                                 "<TITLE>IV. 이사의 경영진단</TITLE><P>끝</P>")
    return _xml("사업보고서", f"""<TITLE>III. 재무에 관한 사항</TITLE><P>요약</P>
<TITLE>3. 연결재무제표 주석</TITLE><TITLE>14. 유형자산</TITLE><P>(단위 : 백만원)</P>{_TABLE.format(d = 7)}
<TITLE>5. 재무제표 주석</TITLE><TITLE>14. 유형자산</TITLE><P>(단위 : 천원)</P>{_TABLE.format(d = 3)}
<TITLE>6. 배당에 관한 사항</TITLE><P>배당</P>""")


def _audit(consolidated: bool, d: int) -> str:
    """첨부 감사보고서 — 기준은 주석 머리말로만 구분된다."""
    head = "주식회사 가나와 그 종속기업" if consolidated else "주식회사 가나"
    name = "연결감사보고서" if consolidated else "감사보고서"
    return _xml(name, f"""<TITLE>독립된 감사인의 감사보고서</TITLE><P>의견</P>
<TITLE>주석</TITLE><P>{head}</P><P>12. 유형자산</P>{_TABLE.format(d = d)}
<TITLE>외부감사 실시내용</TITLE><P>끝</P>""")


def _zip(files: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(file = buf, mode = "w") as z:
        for name, data in files:
            z.writestr(zinfo_or_arcname = name, data = data)
    return buf.getvalue()


def _real_order(main: str, sep: str, cons: str) -> bytes:
    """실제 zip 처럼 감사보고서가 본문보다 앞에 든다."""
    return _zip([(f"{RCEPT}_00760.xml", sep.encode()),
                 (f"{RCEPT}.xml", main.encode()),
                 (f"{RCEPT}_00761.xml", cons.encode())])


class TestReadDocumentZip:
    def test_본문이_먼저_첨부는_파일명_순(self):
        text = read_document_zip(_real_order(_main(), _audit(False, 50), _audit(True, 60)), RCEPT)
        names = [text.index(n) for n in ("<DOCUMENT-NAME>사업보고서", "<DOCUMENT-NAME>감사보고서",
                                         "<DOCUMENT-NAME>연결감사보고서")]
        assert names == sorted(names)

    def test_xml_선언은_첫_파일에만_남는다(self):
        text = read_document_zip(_real_order(_main(), _audit(False, 50), _audit(True, 60)), RCEPT)
        assert text.startswith("<?xml")
        assert text.count("<?xml") == 1
        assert text.count("<DOCUMENT ") == 3

    def test_파일마다_인코딩이_달라도_읽는다(self):
        blob = _zip([(f"{RCEPT}.xml", _main().encode("utf-8")),
                     (f"{RCEPT}_00760.xml", _audit(False, 50).encode("euc-kr"))])
        text = read_document_zip(blob, RCEPT)
        assert "<DOCUMENT-NAME>사업보고서" in text and "<DOCUMENT-NAME>감사보고서" in text

    def test_xml_이_아닌_파일은_건너뛴다(self):
        blob = _zip([("image.jpg", b"\xff\xd8"), (f"{RCEPT}.xml", _main().encode())])
        assert read_document_zip(blob, RCEPT).count("<DOCUMENT ") == 1

    def test_xml_이_없으면_DartError(self):
        with pytest.raises(DartError):
            read_document_zip(_zip([("readme.txt", b"x")]), RCEPT)

    def test_get_report_는_이어_붙인_원문을_돌려준다(self):
        class FakeClient:
            def call_bytes(self, path, **params):
                assert path == "document.xml" and params == {"rcept_no": RCEPT}
                return _real_order(_main(), _audit(False, 50), _audit(True, 60))

        report = get_report(FakeClient(), {"rcept_no": RCEPT, "rcept_dt": "20240319",
                                           "report_nm": "사업보고서 (2023.12)"})
        assert report["rcept_dt"] == "20240319" and report["report_nm"] == "사업보고서 (2023.12)"
        assert report["file_cts"].count("<DOCUMENT ") == 3


class TestExtractOnConcatenated:
    """이어 붙인 문서에서도 derived.extract 가 본문만 있을 때와 같게 읽는다."""

    def test_본문_주석을_쓰고_결과는_본문만_있을_때와_같다(self):
        text = read_document_zip(_real_order(_main(), _audit(False, 50), _audit(True, 60)), RCEPT)
        for fs in ("CFS", "OFS"):
            assert extract.da_note_sections(text, fs) == extract.da_note_sections(_main(), fs)
        assert "(7)" in extract.da_note_sections(text, "CFS")["text"]
        assert "(3)" in extract.da_note_sections(text, "OFS")["text"]

    def test_예전처럼_첫_파일만_있으면_한_기준만_읽힌다(self):
        """고치기 전 상태 재현 — 별도 감사보고서만 남으면 연결은 표 없음."""
        sep_only = _audit(False, 50)
        assert extract.da_note_sections(sep_only, "CFS") is None
        assert extract.da_note_sections(sep_only, "OFS") is not None

    def test_본문에_주석이_없으면_감사보고서_두_개에서_기준별로_찾는다(self):
        text = read_document_zip(_real_order(_main(notes = False), _audit(False, 50),
                                             _audit(True, 60)), RCEPT)
        cfs = extract.da_note_sections(text, "CFS")
        ofs = extract.da_note_sections(text, "OFS")
        assert "(60)" in cfs["text"] and "(50)" not in cfs["text"]
        assert "(50)" in ofs["text"] and "(60)" not in ofs["text"]

    def test_본문_마지막_주석_영역이_첨부_파일로_번지지_않는다(self):
        """본문이 주석에서 끝나도 영역은 본문 파일 경계에서 멈춘다."""
        main = _xml("사업보고서", f"""<TITLE>III. 재무에 관한 사항</TITLE>
<TITLE>5. 재무제표 주석</TITLE><TITLE>14. 유형자산</TITLE>{_TABLE.format(d = 3)}""")
        text = read_document_zip(_real_order(main, _audit(False, 50), _audit(True, 60)), RCEPT)
        start, end, _ = extract.note_regions(text)["OFS"]
        assert end <= text.index("<DOCUMENT-NAME>감사보고서")
        ofs = extract.da_note_sections(text, "OFS")["text"]
        assert "(3)" in ofs and "(50)" not in ofs and "(60)" not in ofs

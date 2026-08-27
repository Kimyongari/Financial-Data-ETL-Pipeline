"""dart/datas.py — corpCode.xml 파싱과 상장사 필터 테스트."""
from __future__ import annotations

import io
import zipfile

from dart.datas import chunked, fetch_corp_list, listed_only

XML = """<?xml version="1.0" encoding="UTF-8"?>
<result>
  <list><corp_code>00126380</corp_code><corp_name>삼성전자(주)</corp_name>
        <stock_code>005930</stock_code><modify_date>20260401</modify_date></list>
  <list><corp_code>00164779</corp_code><corp_name>에스케이하이닉스(주)</corp_name>
        <stock_code>000660</stock_code><modify_date>20260330</modify_date></list>
  <list><corp_code>00999999</corp_code><corp_name>비상장회사</corp_name>
        <stock_code> </stock_code><modify_date>20260101</modify_date></list>
  <list><corp_code>00888888</corp_code><corp_name>종목코드없음</corp_name>
        <stock_code></stock_code><modify_date>20260101</modify_date></list>
  <list><corp_code>00777777</corp_code><corp_name>형식이상</corp_name>
        <stock_code>12345</stock_code><modify_date>20260101</modify_date></list>
</result>
"""


def _zip_of(xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(file = buf, mode = "w") as z:
        z.writestr(zinfo_or_arcname = "CORPCODE.xml", data = xml.encode(encoding = "utf-8"))
    return buf.getvalue()


class FakeClient:
    def __init__(self, blob):
        self.blob = blob

    def call_bytes(self, path, **params):
        return self.blob


def test_전체_파싱():
    corps = fetch_corp_list(client = FakeClient(blob = _zip_of(xml = XML)))
    assert len(corps) == 5
    assert corps[0] == {
        "corp_code": "00126380",
        "corp_name": "삼성전자(주)",
        "stock_code": "005930",
        "modify_date": "20260401",
    }


def test_공백_종목코드는_None_으로_정리된다():
    """OpenDART 는 비상장 법인의 stock_code 를 공백으로 채워 보낸다."""
    corps = fetch_corp_list(client = FakeClient(blob = _zip_of(xml = XML)))
    by_code = {c["corp_code"]: c for c in corps}
    assert by_code["00999999"]["stock_code"] is None   # " "
    assert by_code["00888888"]["stock_code"] is None   # ""


def test_상장사_필터():
    corps = fetch_corp_list(client = FakeClient(blob = _zip_of(xml = XML)))
    listed = listed_only(corps = corps)
    codes = {c["corp_code"] for c in listed}
    assert codes == {"00126380", "00164779"}
    # 6자리가 아닌 12345 는 제외된다
    assert "00777777" not in codes


def test_비이스케이프_문자가_있어도_파싱된다():
    """DART XML 은 & 를 이스케이프하지 않고 보내는 일이 있다 (recover=True)."""
    broken = XML.replace("삼성전자(주)", "삼성 & 전자")
    corps = fetch_corp_list(client = FakeClient(blob = _zip_of(xml = broken)))
    assert len(corps) >= 2


class TestChunked:
    def test_균등_분할(self):
        assert chunked(items = list(range(10)), size = 3) == [[0, 1, 2], [3, 4, 5], [6, 7, 8], [9]]

    def test_빈_리스트(self):
        assert chunked(items = [], size = 100) == []

    def test_배치보다_작은_입력(self):
        assert chunked(items = [1, 2], size = 100) == [[1, 2]]

    def test_전체_보존(self):
        items = list(range(3928))
        out = chunked(items = items, size = 100)
        assert len(out) == 40
        assert [x for c in out for x in c] == items


# ─────────────────────────────────────────────────────────────────────────────
#  get_reports_meta — 페이지네이션 경합 시 중복 제거
# ─────────────────────────────────────────────────────────────────────────────

from dart.datas import get_reports_meta  # noqa: E402


class FakePagedClient:
    """1페이지를 받은 뒤 새 공시가 접수돼 목록이 밀린 상황을 흉내낸다.

    1페이지 마지막 건(R3)이 2페이지 첫 건으로 다시 나타난다.
    """

    def __init__(self):
        self.pages = {
            "1": {"status": "000", "total_page": 2,
                  "list": [{"rcept_no": "R1"}, {"rcept_no": "R2"}, {"rcept_no": "R3"}]},
            "2": {"status": "000", "total_page": 2,
                  "list": [{"rcept_no": "R3"}, {"rcept_no": "R4"}]},
        }

    def call_json(self, path, **params):
        return self.pages[params["page_no"]]


def test_페이지_걸침_중복은_한_번만_나온다():
    reports = get_reports_meta(client = FakePagedClient(), corp_code = "00000000")
    rcept_nos = [r["rcept_no"] for r in reports]
    assert rcept_nos == ["R1", "R2", "R3", "R4"]   # R3 이 한 번만, 순서 유지

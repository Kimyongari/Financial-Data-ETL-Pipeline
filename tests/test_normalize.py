"""정규화 테스트 — 여기가 조용히 틀리기 쉬운 지점이다.

실측으로 확인된 두 함정을 고정한다.

1. OpenDART 는 값이 없을 때 `null` 이 아니라 `""` 또는 `"-"` 를 준다.
   CHECK 가 걸린 컬럼에서는 INSERT 가 **에러로 죽고**, CHECK 가 없는
   char(n) 컬럼에서는 **공백 패딩된 빈 문자열이 조용히 저장**된다.
2. 형식이 어긋난 값 하나가 execute_values 배치 전체를 죽인다.
   그래서 미리 검증해 None 으로 낮추고 경고를 남긴다.
"""
from __future__ import annotations

import datetime as dt

import pytest
from dart.normalize import (
    COLUMNS,
    clean,
    digits_only,
    normalize_company,
    to_date,
)

# 실제 OpenDART company.json 응답 형태 (삼성전자)
SAMSUNG = {
    "status": "000",
    "message": "정상",
    "corp_code": "00126380",
    "corp_name": "삼성전자(주)",
    "corp_name_eng": "SAMSUNG ELECTRONICS CO,.LTD",
    "stock_name": "삼성전자",
    "stock_code": "005930",
    "ceo_nm": "한종희, 전영현",
    "corp_cls": "Y",
    "jurir_no": "1301110006246",
    "bizr_no": "1248100998",
    "adres": "경기도 수원시 영통구  삼성로 129 (매탄동)",
    "hm_url": "www.samsung.com/sec",
    "ir_url": "",
    "phn_no": "031-200-1114",
    "fax_no": "031-200-7538",
    "induty_code": "26410",
    "est_dt": "19690113",
    "acc_mt": "12",
}


class TestClean:
    @pytest.mark.parametrize("raw", ["", " ", "  ", "-", "―", "N/A", "n/a", "없음", None])
    def test_빈값은_None(self, raw):
        assert clean(v = raw) is None

    def test_앞뒤_공백_제거(self):
        assert clean(v = "  삼성전자  ") == "삼성전자"

    def test_정상값_유지(self):
        assert clean(v = "005930") == "005930"


class TestToDate:
    def test_YYYYMMDD(self):
        assert to_date(v = "19690113") == dt.date(1969, 1, 13)

    @pytest.mark.parametrize("raw", ["1969-01-13", "1969.01.13", "1969/01/13"])
    def test_구분자_허용(self, raw):
        assert to_date(v = raw) == dt.date(1969, 1, 13)

    @pytest.mark.parametrize("raw", ["", "-", "1969", "19690199", "abcdefgh", "196901", None])
    def test_형식_아니면_None(self, raw):
        assert to_date(v = raw) is None


class TestDigitsOnly:
    def test_하이픈_제거(self):
        assert digits_only(v = "124-81-00998") == "1248100998"

    def test_빈값(self):
        assert digits_only(v = "") is None
        assert digits_only(v = "-") is None


class TestNormalizeCompany:
    def test_정상_응답(self):
        row, warn = normalize_company(raw = SAMSUNG)
        assert warn == []
        assert row is not None
        assert len(row) == len(COLUMNS)

        d = dict(zip(COLUMNS, row, strict=True))
        assert d["corp_code"] == "00126380"
        assert d["stock_code"] == "005930"
        assert d["corp_cls"] == "Y"
        assert d["est_dt"] == dt.date(1969, 1, 13)
        assert d["acc_mt"] == "12"
        assert d["jurir_no"] == "1301110006246"
        assert d["bizr_no"] == "1248100998"
        # ir_url 이 "" 였다 → None 이어야 한다. 이게 핵심.
        assert d["ir_url"] is None

    def test_빈문자열은_전부_None(self):
        raw = {k: "" for k in SAMSUNG}
        raw["corp_code"] = "00126380"
        raw["corp_name"] = "테스트"
        row, _ = normalize_company(raw = raw)
        d = dict(zip(COLUMNS, row, strict=True))
        for col in COLUMNS:
            if col in ("corp_code", "corp_name"):
                continue
            assert d[col] is None, f"{col} 이 None 이 아니다: {d[col]!r}"

    def test_corp_code_형식_불가면_건너뜀(self):
        row, warn = normalize_company(raw = {"corp_code": "123", "corp_name": "X"})
        assert row is None
        assert "corp_code" in warn[0]

    def test_corp_name_없으면_건너뜀(self):
        # corp_name 은 NOT NULL 이라 적재가 불가능하다
        row, warn = normalize_company(raw = {"corp_code": "00126380", "corp_name": ""})
        assert row is None
        assert "corp_name" in warn[0]

    def test_stock_code_6자리_아니면_NULL_로_낮춤(self):
        raw = {**SAMSUNG, "stock_code": "12345"}
        row, warn = normalize_company(raw = raw)
        d = dict(zip(COLUMNS, row, strict=True))
        assert d["stock_code"] is None
        assert any("stock_code" in w for w in warn)

    def test_corp_cls_범위_밖이면_NULL(self):
        raw = {**SAMSUNG, "corp_cls": "Z"}
        row, warn = normalize_company(raw = raw)
        assert dict(zip(COLUMNS, row, strict=True))["corp_cls"] is None
        assert any("corp_cls" in w for w in warn)

    def test_acc_mt_한자리는_0채움(self):
        raw = {**SAMSUNG, "acc_mt": "3"}
        row, warn = normalize_company(raw = raw)
        assert dict(zip(COLUMNS, row, strict=True))["acc_mt"] == "03"
        assert warn == []

    @pytest.mark.parametrize("bad", ["13", "00", "1월", "99"])
    def test_acc_mt_범위_밖이면_NULL(self, bad):
        raw = {**SAMSUNG, "acc_mt": bad}
        row, warn = normalize_company(raw = raw)
        assert dict(zip(COLUMNS, row, strict=True))["acc_mt"] is None
        assert any("acc_mt" in w for w in warn)

    def test_bizr_no_길이_이상이면_NULL(self):
        # 실제로 전체 적재에서 39건 발생했다 (5·6·7·16자)
        raw = {**SAMSUNG, "bizr_no": "12345"}
        row, warn = normalize_company(raw = raw)
        assert dict(zip(COLUMNS, row, strict=True))["bizr_no"] is None
        assert any("bizr_no" in w for w in warn)

    def test_induty_code_는_길이_검증하지_않는다(self):
        # OpenDART 가 원본부터 2~5자를 섞어 준다 (실측: 2자 44 / 3자 1378 / 4자 478 / 5자 2028)
        for code in ["26", "264", "2641", "26410"]:
            row, warn = normalize_company(raw = {**SAMSUNG, "induty_code": code})
            assert dict(zip(COLUMNS, row, strict=True))["induty_code"] == code
            assert not any("induty_code" in w for w in warn)

    def test_컬럼_순서가_COLUMNS_와_일치(self):
        row, _ = normalize_company(raw = SAMSUNG)
        assert len(row) == len(COLUMNS) == 17


# ─────────────────────────────────────────────────────────────────────────────
#  normalize_report_meta / normalize_report_origin
# ─────────────────────────────────────────────────────────────────────────────

from dart.normalize import (  # noqa: E402
    REPORT_META_COLUMNS,
    REPORT_ORIGIN_COLUMNS,
    normalize_report_meta,
    normalize_report_origin,
)

# 실제 list.json 응답 형태
META_RAW = {
    "corp_code": "00126380", "corp_name": "삼성전자", "stock_code": "005930",
    "corp_cls": "Y", "report_nm": "사업보고서 (2025.12)", "rcept_no": "20260310002820",
    "flr_nm": "삼성전자", "rcept_dt": "20260310", "rm": "연",
}


class TestNormalizeReportMeta:
    def test_정상_변환(self):
        row, warn = normalize_report_meta(raw = META_RAW)
        assert warn == []
        assert len(row) == len(REPORT_META_COLUMNS)
        assert row[0] == "20260310002820"
        assert row[7] == dt.date(2026, 3, 10)          # rcept_dt 는 date 로

    def test_rm_은_절대_자르지_않는다(self):
        # 한 글자로 자르면 정정 이력을 잃는다 — "유정" 같은 조합 그대로
        row, _ = normalize_report_meta(raw = {**META_RAW, "rm": "유정"})
        assert row[8] == "유정"

    def test_rm_빈_문자열은_None(self):
        row, _ = normalize_report_meta(raw = {**META_RAW, "rm": ""})
        assert row[8] is None

    def test_rcept_no_형식_불가면_건너뜀(self):
        row, warn = normalize_report_meta(raw = {**META_RAW, "rcept_no": "123"})
        assert row is None and warn

    def test_check_컬럼은_경고와_함께_NULL로(self):
        row, warn = normalize_report_meta(
            raw = {**META_RAW, "corp_cls": "X", "stock_code": "12345"})
        assert row is not None
        assert row[2] is None and row[4] is None
        assert len(warn) == 2


class TestNormalizeReportOrigin:
    REPORT = {"rcept_no": "20260310002820", "rcept_dt": "20260310",
              "report_nm": "사업보고서 (2025.12)", "file_cts": "<DOCUMENT>…</DOCUMENT>"}

    def test_정상_변환(self):
        row, warn = normalize_report_origin(report = self.REPORT)
        assert warn == []
        assert len(row) == len(REPORT_ORIGIN_COLUMNS)
        assert row[1] == dt.date(2026, 3, 10)

    def test_rcept_dt_가_date_객체여도_된다(self):
        # repo.pending_doc_metas() 는 DB 에서 읽으므로 date 로 들어온다
        row, _ = normalize_report_origin(
            report = {**self.REPORT, "rcept_dt": dt.date(2026, 3, 10)})
        assert row[1] == dt.date(2026, 3, 10)

    def test_원문이_비면_건너뜀(self):
        row, warn = normalize_report_origin(report = {**self.REPORT, "file_cts": "  "})
        assert row is None and warn


# ─────────────────────────────────────────────────────────────────────────────
#  normalize_corp (corpCode.xml → corp_list)
# ─────────────────────────────────────────────────────────────────────────────

from dart.normalize import CORP_LIST_COLUMNS, normalize_corp  # noqa: E402


class TestNormalizeCorp:
    RAW = {"corp_code": "00126380", "corp_name": "삼성전자(주)",
           "stock_code": "005930", "modify_date": "20260401"}

    def test_상장사_정상_변환(self):
        row, warn = normalize_corp(raw = self.RAW)
        assert warn == []
        assert len(row) == len(CORP_LIST_COLUMNS)
        assert row == ("00126380", "삼성전자(주)", "005930", dt.date(2026, 4, 1))

    def test_비상장사도_행이_살아있다(self):
        # corp_list 의 목적이 전체 매핑 — stock_code 없다고 버리면 안 된다
        row, warn = normalize_corp(raw = {**self.RAW, "stock_code": None})
        assert warn == [] and row is not None
        assert row[2] is None

    def test_형식이상_종목코드는_NULL로_낮추고_행은_살린다(self):
        row, warn = normalize_corp(raw = {**self.RAW, "stock_code": "12345"})
        assert row is not None and row[2] is None and warn

    def test_corp_code_불량이면_건너뜀(self):
        row, warn = normalize_corp(raw = {**self.RAW, "corp_code": "999"})
        assert row is None and warn


# ─────────────────────────────────────────────────────────────────────────────
#  normalize_fin_stmt / to_amount (fnlttSinglAcntAll → fin_stmt)
# ─────────────────────────────────────────────────────────────────────────────

import decimal  # noqa: E402

from dart.normalize import FIN_STMT_COLUMNS, normalize_fin_stmt, to_amount  # noqa: E402


class TestToAmount:
    def test_쉼표_문자열(self):
        assert to_amount("455,880,980,000,000") == decimal.Decimal("455880980000000")

    def test_음수(self):
        assert to_amount("-1,234") == decimal.Decimal("-1234")

    def test_빈값과_대시는_None(self):
        assert to_amount("") is None
        assert to_amount("-") is None
        assert to_amount(None) is None

    def test_숫자_아니면_None(self):
        assert to_amount("N/A") is None
        assert to_amount("abc") is None

    def test_Decimal_이라_조단위_오차_없음(self):
        # float 이면 455880980000000.0 근처에서 정밀도를 잃을 수 있다
        v = to_amount("455,880,980,000,001")
        assert v == decimal.Decimal("455880980000001")


# 실제 fnlttSinglAcntAll 응답 형태 + get_stmts 가 태깅한 fs_div
FIN_RAW = {
    "rcept_no": "20260310002820", "reprt_code": "11011", "bsns_year": "2024",
    "corp_code": "00126380", "sj_div": "BS", "sj_nm": "재무상태표",
    "account_id": "ifrs-full_Assets", "account_nm": "자산총계", "account_detail": "-",
    "thstrm_nm": "제 56 기", "thstrm_amount": "514,531,948,000,000",
    "frmtrm_nm": "제 55 기", "frmtrm_amount": "455,880,980,000,000",
    "bfefrmtrm_nm": "제 54 기", "bfefrmtrm_amount": "448,424,507,000,000",
    "ord": "21", "currency": "KRW",
    "fs_div": "CFS",
}


class TestNormalizeFinStmt:
    def test_정상_변환(self):
        row, warn = normalize_fin_stmt(raw = FIN_RAW)
        assert warn == []
        assert len(row) == len(FIN_STMT_COLUMNS)
        assert row[:8] == ("00126380", 2024, "11011", "CFS",
                           "BS", "ifrs-full_Assets", "자산총계", "-")
        assert row[11] == decimal.Decimal("514531948000000")   # thstrm_amount
        assert row[20] == 21                                    # ord

    def test_fs_div_없으면_건너뜀(self):
        # 태깅을 빼먹은 채 들어오면 조용히 잘못 적재되지 않고 걸러진다
        raw = {k: v for k, v in FIN_RAW.items() if k != "fs_div"}
        row, warn = normalize_fin_stmt(raw = raw)
        assert row is None and warn

    def test_account_detail_없으면_대시로(self):
        # PK 일부라 NULL 불가 — 빈값→NULL 공통 규칙의 예외
        row, _ = normalize_fin_stmt(raw = {**FIN_RAW, "account_detail": ""})
        assert row[7] == "-"

    def test_미지의_sj_div_는_건너뜀(self):
        row, warn = normalize_fin_stmt(raw = {**FIN_RAW, "sj_div": "XX"})
        assert row is None and warn

    def test_표준계정코드_미사용도_적재된다(self):
        row, warn = normalize_fin_stmt(
            raw = {**FIN_RAW, "account_id": "-표준계정코드 미사용-"})
        assert row is not None and warn == []

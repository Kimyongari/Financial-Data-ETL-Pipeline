"""derived.calc_metrics 를 채우는 SQL — 컬럼 그룹당 한 문장.

계정 화이트리스트(어떤 account_id 를 합산하는가)의 단일 출처가 이 파일이다.
전부 UPDATE ... FROM (집계) 구조라 몇 번을 다시 돌려도 결과가 같다(멱등).

공통 규칙
    * 손익·현금흐름 금액 = coalesce(thstrm_add_amount, thstrm_amount)  — 누적 우선
    * 재무상태표 금액   = thstrm_amount                                — 잔액
    * sj_div 를 항상 명시 — 자본변동표(SCE)가 같은 계정을 재사용하므로
"""
from __future__ import annotations

# 손익·현금흐름은 누적 우선, 없으면 당기
_FLOW = "coalesce(thstrm_add_amount, thstrm_amount)"
_BAL = "thstrm_amount"


def _sum(amount: str, cond: str) -> str:
    return f"sum({amount}) FILTER (WHERE {cond})"


def _ids(amount: str, sj: str, ids: list[str]) -> str:
    quoted = ", ".join(f"'{i}'" for i in ids)
    return _sum(amount, f"sj_div = '{sj}' AND account_id IN ({quoted})")


# ─────────────────────────────────────────────────────────────────────────────
#  뼈대 — fin_stmt 에 존재하는 (회사×연도×보고서×기준) 조합을 행으로
# ─────────────────────────────────────────────────────────────────────────────

SEED = """
INSERT INTO derived.calc_metrics (corp_code, bsns_year, reprt_code, fs_div)
SELECT DISTINCT corp_code, bsns_year, reprt_code, fs_div
  FROM dart.fin_stmt
ON CONFLICT DO NOTHING
"""


# ─────────────────────────────────────────────────────────────────────────────
#  손익 — revenue / net_income / ebit_op
#  IS(손익계산서) 우선, 없으면 CIS(포괄손익계산서 단일 양식 기업) 폴백
# ─────────────────────────────────────────────────────────────────────────────

# 매출 오태깅 대응 체인 (함정 ①) — 순서가 곧 우선순위다
_REV_CONDS = [
    "account_id = 'ifrs-full_Revenue'",
    "account_id = 'dart_OperatingRevenue'",
    "account_id = 'ifrs-full_RevenueFromContractsWithCustomers'",
    "account_id = 'ifrs-full_GrossProfit' AND account_nm = '영업수익'",
    "account_id = '-표준계정코드 미사용-' AND account_nm = '매출액'",
]
_EBIT_CONDS = [
    "account_id = 'dart_OperatingIncomeLoss'",
    "account_id = 'ifrs-full_ProfitLossFromOperatingActivities'",
]
_NI_CONDS = ["account_id = 'ifrs-full_ProfitLoss'"]


def _chain(conds: list[str]) -> str:
    """IS 에서 체인 순서대로 찾고, 전부 없으면 CIS 에서 같은 순서로."""
    parts = [_sum(_FLOW, f"sj_div = 'IS' AND {c}") for c in conds]
    parts += [_sum(_FLOW, f"sj_div = 'CIS' AND {c}") for c in conds]
    return "COALESCE(" + ", ".join(parts) + ")"


FILL_INCOME = f"""
UPDATE derived.calc_metrics m
   SET revenue = s.revenue, net_income = s.net_income, ebit_op = s.ebit_op
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               {_chain(_REV_CONDS)}  AS revenue,
               {_chain(_NI_CONDS)}   AS net_income,
               {_chain(_EBIT_CONDS)} AS ebit_op
          FROM dart.fin_stmt
         WHERE sj_div IN ('IS', 'CIS')
         GROUP BY 1, 2, 3, 4) s
 WHERE (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (s.corp_code, s.bsns_year, s.reprt_code, s.fs_div)
   AND (m.revenue, m.net_income, m.ebit_op)
       IS DISTINCT FROM (s.revenue, s.net_income, s.ebit_op)
"""


# ─────────────────────────────────────────────────────────────────────────────
#  CAPEX — 현금흐름표(CF). 표준 계정이 하나라도 있으면 표준만, 전무하면 계정명 폴백
# ─────────────────────────────────────────────────────────────────────────────

_CAPEX_PPE = ["ifrs-full_PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "dart_PurchaseOfOtherPropertyPlantAndEquipment"]
_CAPEX_INTANG = ["ifrs-full_PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
                 "dart_PurchaseOfOtherIntangibleAssets",
                 "dart_PurchaseOfIntangibleAssetsOtherThanGoodwill",
                 "dart_PurchaseOfIntangibleAssetsUnderDevelopment"]
_PPE_DISPOSAL = ["ifrs-full_ProceedsFromSalesOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
                 "dart_ProceedsFromSalesOfOtherPropertyPlantAndEquipment"]


def _nm_like(patterns: list[str]) -> str:
    likes = " OR ".join(f"account_nm LIKE '{p}'" for p in patterns)
    return _sum(_FLOW, f"sj_div = 'CF' AND account_id = '-표준계정코드 미사용-' AND ({likes})")


FILL_CAPEX = f"""
UPDATE derived.calc_metrics m
   SET capex = s.capex, net_capex = s.capex - coalesce(s.disposal, 0)
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               CASE WHEN ppe IS NULL AND intang IS NULL THEN NULL
                    ELSE coalesce(ppe, 0) + coalesce(intang, 0) END AS capex,
               disposal
          FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
                       COALESCE({_ids(_FLOW, 'CF', _CAPEX_PPE)},
                                {_nm_like(['%유형자산의 취득%', '%유형자산의 증가%'])}) AS ppe,
                       COALESCE({_ids(_FLOW, 'CF', _CAPEX_INTANG)},
                                {_nm_like(['%무형자산의 취득%', '%무형자산의 증가%'])}) AS intang,
                       COALESCE({_ids(_FLOW, 'CF', _PPE_DISPOSAL)},
                                {_nm_like(['%유형자산의 처분%', '%유형자산의 감소%'])}) AS disposal
                  FROM dart.fin_stmt
                 WHERE sj_div = 'CF'
                 GROUP BY 1, 2, 3, 4) t) s
 WHERE (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (s.corp_code, s.bsns_year, s.reprt_code, s.fs_div)
   AND s.capex IS NOT NULL
   AND (m.capex, m.net_capex)
       IS DISTINCT FROM (s.capex, s.capex - coalesce(s.disposal, 0))
"""


# ─────────────────────────────────────────────────────────────────────────────
#  순차입금 — 재무상태표(BS). 잔액이므로 thstrm_amount 만
# ─────────────────────────────────────────────────────────────────────────────

_DEBT = ["ifrs-full_ShorttermBorrowings", "ifrs-full_CurrentPortionOfLongtermBorrowings",
         "ifrs-full_LongtermBorrowings", "dart_LongTermBorrowingsGross",
         "ifrs-full_NoncurrentPortionOfNoncurrentLoansReceived",
         "ifrs-full_CurrentLoansReceivedAndCurrentPortionOfNoncurrentLoansReceived",
         "ifrs-full_CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings",
         "dart_CurrentPortionOfConvertibleBonds",
         "ifrs-full_NoncurrentPortionOfNoncurrentBondsIssued", "dart_ConvertibleBonds",
         "dart_CurrentPortionOfBonds",
         "ifrs-full_CurrentBondsIssuedAndCurrentPortionOfNoncurrentBondsIssued"]
_LEASE = ["ifrs-full_NoncurrentLeaseLiabilities", "ifrs-full_CurrentLeaseLiabilities"]
_CASH = ["ifrs-full_CashAndCashEquivalents",
         "ifrs-full_ShorttermDepositsNotClassifiedAsCashEquivalents"]
_OTHERFIN = ["ifrs-full_OtherCurrentFinancialLiabilities",
             "ifrs-full_OtherNoncurrentFinancialLiabilities"]

FILL_NETDEBT = f"""
UPDATE derived.calc_metrics m
   SET debt = s.debt, cash = s.cash, other_fin_liab = s.otherfin,
       net_debt = s.net_debt,
       net_debt_incl = s.net_debt + coalesce(s.otherfin, 0)
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               CASE WHEN d IS NULL AND l IS NULL THEN NULL
                    ELSE coalesce(d, 0) + coalesce(l, 0) END AS debt,
               c AS cash, o AS otherfin,
               CASE WHEN d IS NULL AND l IS NULL AND c IS NULL THEN NULL
                    ELSE coalesce(d, 0) + coalesce(l, 0) - coalesce(c, 0) END AS net_debt
          FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
                       {_ids(_BAL, 'BS', _DEBT)}     AS d,
                       {_ids(_BAL, 'BS', _LEASE)}    AS l,
                       {_ids(_BAL, 'BS', _CASH)}     AS c,
                       {_ids(_BAL, 'BS', _OTHERFIN)} AS o
                  FROM dart.fin_stmt
                 WHERE sj_div = 'BS'
                 GROUP BY 1, 2, 3, 4) t) s
 WHERE (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (s.corp_code, s.bsns_year, s.reprt_code, s.fs_div)
   AND s.net_debt IS NOT NULL
   AND (m.debt, m.cash, m.other_fin_liab, m.net_debt)
       IS DISTINCT FROM (s.debt, s.cash, s.otherfin, s.net_debt)
"""

FILL_NCI = f"""
UPDATE derived.calc_metrics m
   SET nci = s.nci
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               {_ids(_BAL, 'BS', ['ifrs-full_NoncontrollingInterests'])} AS nci
          FROM dart.fin_stmt
         WHERE sj_div = 'BS'
         GROUP BY 1, 2, 3, 4) s
 WHERE (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (s.corp_code, s.bsns_year, s.reprt_code, s.fs_div)
   AND s.nci IS NOT NULL AND m.nci IS DISTINCT FROM s.nci
"""


# ─────────────────────────────────────────────────────────────────────────────
#  감가상각 — 1순위 fca (CF 표준 4계정, 결정적)
# ─────────────────────────────────────────────────────────────────────────────

_DA_PARTS = ["ifrs-full_AdjustmentsForDepreciationExpense",
             # 실측 보강(2026-08-26): dart_ 접두 변형이 ifrs-full_ 보다 흔하다
             # (729곳 vs 651곳) — 복원 명세에는 없었으나 빼면 커버리지 절반이 날아간다
             "dart_AdjustmentsForDepreciationExpense",
             "dart_AdjustmentsForDepreciationRightofuseAssets",
             "ifrs-full_AdjustmentsForAmortisationExpense",
             "dart_AdjustmentsForAmortisationExpense",
             "dart_AdjustmentsForDepreciationInvestmentProperty"]

FILL_DA_FCA = f"""
UPDATE derived.calc_metrics m
   SET da = s.da, da_source = 'fca'
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               COALESCE({_ids(_FLOW, 'CF', _DA_PARTS)},
                        {_sum(_FLOW, "sj_div = 'CF' AND account_id LIKE '%DepreciationAndAmortisationExpense'")}
               ) AS da
          FROM dart.fin_stmt
         WHERE sj_div = 'CF'
         GROUP BY 1, 2, 3, 4) s
 WHERE (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (s.corp_code, s.bsns_year, s.reprt_code, s.fs_div)
   AND s.da IS NOT NULL
   AND (m.da IS DISTINCT FROM s.da OR m.da_source IS DISTINCT FROM 'fca')
"""

# 2순위 llm — 게이트 통과분만. 하위 등급(diff·approx)이 먼저 채운 행은 대체한다
# (지난 실행의 근사값 위에 나중에 게이트를 통과한 실측 파싱값이 도착하는 경우)
FILL_DA_LLM = """
UPDATE derived.calc_metrics m
   SET da = l.da_won, da_source = 'llm'
  FROM (SELECT corp_code, bsns_year, reprt_code, fs_div,
               (coalesce(da_ppe, 0) + coalesce(da_intang, 0)
                + coalesce(da_rou, 0) + coalesce(da_invprop, 0))
               * CASE unit WHEN '천원' THEN 1000 WHEN '백만원' THEN 1000000 ELSE 1 END
               AS da_won
          FROM derived.llm_da
         WHERE gate_passed AND parse_status = 'done') l
 WHERE (m.da IS NULL OR m.da_source IN ('diff', 'approx'))
   AND (m.corp_code, m.bsns_year, m.reprt_code, m.fs_div)
     = (l.corp_code, l.bsns_year, l.reprt_code, l.fs_div)
   AND (m.da IS DISTINCT FROM l.da_won OR m.da_source IS DISTINCT FROM 'llm')
"""

# 3순위 diff — 같은 회사·기준·연도의 fca 누적 앵커(케이스 1 수치)로 빈 슬롯을
# 차감·비례 산출한다. 누적 시계열은 0 ≤ Q1 ≤ 반기 ≤ 3Q ≤ 연간 로 단조라서:
#   양방 앵커  →  보간: (아래 앵커 + 위 앵커) / 2       (구간이 실측으로 좁혀짐)
#   위쪽만     →  비례: 위 앵커 × 경과분기 비율          (누적은 0 에서 출발)
#   아래쪽만   →  외삽: 아래 앵커 × 경과분기 비율        (예: 연간 ≈ 3Q × 4/3)
# 앵커가 fca(공시 확정치)라 approx(연간 프로레이트)보다 근거가 가깝지만, 균등
# 발생 가정은 같으므로 근사 등급이다. 실측 수확 ~640슬롯 (2026-08 기준).
FILL_DA_DIFF = """
WITH ord(reprt, o) AS (
    VALUES ('11013', 1), ('11012', 2), ('11014', 3), ('11011', 4)
), fca AS (
    SELECT m.corp_code, m.fs_div, m.bsns_year, o.o, m.da
      FROM derived.calc_metrics m JOIN ord o ON o.reprt = m.reprt_code
     WHERE m.da_source = 'fca' AND m.da >= 0
), tgt AS (
    SELECT m.corp_code, m.fs_div, m.bsns_year, m.reprt_code, o.o,
           lo.da AS lo, lo.o AS lo_o, hi.da AS hi, hi.o AS hi_o
      FROM derived.calc_metrics m
      JOIN ord o ON o.reprt = m.reprt_code
      LEFT JOIN LATERAL (
            SELECT f.da, f.o FROM fca f
             WHERE f.corp_code = m.corp_code AND f.fs_div = m.fs_div
               AND f.bsns_year = m.bsns_year AND f.o < o.o
             ORDER BY f.o DESC LIMIT 1) lo ON true
      LEFT JOIN LATERAL (
            SELECT f.da, f.o FROM fca f
             WHERE f.corp_code = m.corp_code AND f.fs_div = m.fs_div
               AND f.bsns_year = m.bsns_year AND f.o > o.o
             ORDER BY f.o LIMIT 1) hi ON true
     WHERE m.da IS NULL
       AND (lo.da IS NOT NULL OR hi.da IS NOT NULL)
)
UPDATE derived.calc_metrics m
   SET da = v.da, da_source = 'diff'
  FROM (SELECT corp_code, fs_div, bsns_year, reprt_code,
               CASE WHEN lo IS NOT NULL AND hi IS NOT NULL AND lo <= hi
                         THEN (lo + hi) / 2.0
                    WHEN hi IS NOT NULL THEN hi * o::numeric / hi_o
                    WHEN lo IS NOT NULL THEN lo * o::numeric / lo_o
               END AS da
          FROM tgt) v
 WHERE m.da IS NULL AND v.da IS NOT NULL AND v.da >= 0
   AND (m.corp_code, m.fs_div, m.bsns_year, m.reprt_code)
     = (v.corp_code, v.fs_div, v.bsns_year, v.reprt_code)
"""

# 4순위 approx — 같은 해 연간 da × 경과분기/4. 연간이 없으면(당해年) 전년 연간으로
_APPROX_TMPL = """
UPDATE derived.calc_metrics q
   SET da = a.da * f.factor, da_source = 'approx'
  FROM derived.calc_metrics a,
       (VALUES ('11013', 0.25), ('11012', 0.5), ('11014', 0.75)) f(reprt, factor)
 WHERE q.da IS NULL AND q.reprt_code = f.reprt
   AND a.corp_code = q.corp_code AND a.fs_div = q.fs_div
   AND a.reprt_code = '11011' AND a.bsns_year = q.bsns_year{offset}
   AND a.da IS NOT NULL AND a.da_source IN ('fca', 'llm')
"""
FILL_DA_APPROX_SAME_YEAR = _APPROX_TMPL.format(offset = "")
FILL_DA_APPROX_PREV_YEAR = _APPROX_TMPL.format(offset = " - 1")

FILL_EBITDA = """
UPDATE derived.calc_metrics m
   SET ebitda_op = m.ebit_op + m.da
 WHERE m.ebit_op IS NOT NULL AND m.da IS NOT NULL
   AND m.ebitda_op IS DISTINCT FROM m.ebit_op + m.da
"""


# ─────────────────────────────────────────────────────────────────────────────
#  llm_da — 대상 등록·게이트·요약
# ─────────────────────────────────────────────────────────────────────────────

# da 가 비었고(fca 로 못 채움) 원문이 있는 보고서를 대상으로 등록한다.
# 한 원문(rcept_no)에 연결·별도 행이 모두 비어 있으면 연결(CFS)을 우선한다.
LLM_SEED_TARGETS = """
INSERT INTO derived.llm_da (rcept_no, corp_code, bsns_year, reprt_code, fs_div)
SELECT DISTINCT ON (r.rcept_no)
       r.rcept_no, m.corp_code, m.bsns_year, m.reprt_code, m.fs_div
  FROM derived.calc_metrics m
  JOIN dart.report_meta r
    ON r.corp_code = m.corp_code AND r.bsns_year = m.bsns_year
   AND r.reprt_code = m.reprt_code AND r.doc_status = 'done'
 WHERE m.da IS NULL
 ORDER BY r.rcept_no, (m.fs_div = 'CFS') DESC
ON CONFLICT (rcept_no) DO NOTHING
"""

# 게이트 기각분을 pending 으로 되돌린다 — 수동 트리거마다 재파싱하기 위해.
# 같은 입력이라도 모델 라우팅·샘플링이 달라 회차마다 결과가 흔들리므로(±수건 실측)
# 재시도 가치가 있다. 단 무한 재과금을 막기 위해 시도 횟수 상한(%s)까지만.
# 이전 값·게이트 기록은 재파싱이 덮어쓰므로 지우지 않는다 (parse_status 만 되돌림).
LLM_RESET_REJECTED = """
UPDATE derived.llm_da
   SET parse_status = 'pending', gate_passed = NULL,
       gate_ratio = NULL, gate_basis = NULL
 WHERE parse_status = 'done' AND gate_passed = false
   AND parse_attempts < %s
"""

# 배치 재시도용 — 주어진 접수번호 중 아직 pending 인 것만 (타임아웃으로 죽은
# 배치가 재시도될 때 이미 저장된 건을 다시 파싱해 이중 과금하지 않기 위함)
LLM_STILL_PENDING = """
SELECT rcept_no FROM derived.llm_da
 WHERE rcept_no = ANY(%s) AND parse_status = 'pending'
 ORDER BY rcept_no
"""

# 연간(11011)을 먼저 파싱한다 — 연간이 분기 게이트의 기준이 되므로 (게이트 절 참조)
LLM_PENDING = """
SELECT rcept_no FROM derived.llm_da
 WHERE parse_status = 'pending'
 ORDER BY (reprt_code = '11011') DESC NULLS LAST, rcept_no
"""

LLM_SAVE = """
UPDATE derived.llm_da
   SET da_ppe = %s, da_intang = %s, da_rou = %s, da_invprop = %s,
       unit = %s, fs_div = coalesce(%s, fs_div), src_titles = %s,
       parse_status = %s, parse_err = %s, model = %s, parsed_at = now(),
       parse_attempts = parse_attempts + 1
 WHERE rcept_no = %s
"""

# ── 게이트 3층 — 정답 없는 회사(=LLM 대상)를 검증하는 방어층 ─────────────────
#
# 절대 정답(fca)이 없어서 LLM 을 쓰는 것이므로, "정답 대조" 대신 세 겹으로 거른다:
#   ① asset_scale   연간 da / 상각대상자산 잔액(BS, 결정적으로 앎) — 규모 타당성.
#                    단위 오인(×194 실측) 같은 큰 오류를 잡는다
#   ② annual_*      분기 da 를 연간 da 대비 ÷4·÷2·×¾ 로 교차검증.
#                    기준은 fca 연간 우선, 없으면 ①을 통과한 LLM 연간
#   ③ timeseries    ①을 통과한 연간도 인접 연도 fca 와 크게 어긋나면 기각
# 그래서 파싱 순서가 연간 우선이다(LLM_PENDING의 ORDER BY) — 연간이 분기의 기준이 된다.

_DA_WON = """(coalesce(l.da_ppe,0) + coalesce(l.da_intang,0)
              + coalesce(l.da_rou,0) + coalesce(l.da_invprop,0))
             * CASE l.unit WHEN '천원' THEN 1000 WHEN '백만원' THEN 1000000 ELSE 1 END"""

# 상각대상자산 잔액 (규모 타당성의 분모)
_ASSET_BASE_IDS = ["ifrs-full_PropertyPlantAndEquipment",
                   "ifrs-full_IntangibleAssetsOtherThanGoodwill",
                   "ifrs-full_RightofuseAssets",
                   "ifrs-full_InvestmentProperty"]

# ① 연간 — 자산 잔액 대비 규모 타당성. 밴드 파라미터 (low, high)
GATE_ANNUAL_SCALE = f"""
WITH llm AS (
    SELECT l.rcept_no, l.corp_code, l.bsns_year,
           coalesce(l.fs_div, 'CFS') AS want_fs,
           {_DA_WON} AS da_won
      FROM derived.llm_da l
     WHERE l.parse_status = 'done' AND l.gate_passed IS NULL AND l.reprt_code = '11011'
), assets AS (
    SELECT f.corp_code, f.bsns_year, f.fs_div, sum(f.thstrm_amount) AS base
      FROM dart.fin_stmt f
     WHERE f.sj_div = 'BS' AND f.reprt_code = '11011'
       AND f.account_id IN ({", ".join(f"'{i}'" for i in _ASSET_BASE_IDS)})
       AND (f.corp_code, f.bsns_year) IN (SELECT corp_code, bsns_year FROM llm)
     GROUP BY 1, 2, 3
)
UPDATE derived.llm_da t
   SET gate_ratio = llm.da_won / a.base,
       gate_passed = (llm.da_won / a.base) BETWEEN %s AND %s,
       gate_basis = 'asset_scale'
  FROM llm
  JOIN LATERAL (
        SELECT base, fs_div FROM assets a
         WHERE a.corp_code = llm.corp_code AND a.bsns_year = llm.bsns_year AND a.base > 0
         ORDER BY (a.fs_div = llm.want_fs) DESC, (a.fs_div = 'CFS') DESC
         LIMIT 1) a ON true
 WHERE t.rcept_no = llm.rcept_no AND llm.da_won > 0
"""

# ③ 연간 — 인접 연도 fca 연간과 크게 어긋나면 기각 (①을 통과한 것만 재검)
GATE_ANNUAL_TIMESERIES = f"""
WITH llm AS (
    SELECT l.rcept_no, l.corp_code, l.bsns_year, {_DA_WON} AS da_won
      FROM derived.llm_da l
     WHERE l.parse_status = 'done' AND l.reprt_code = '11011'
       AND l.gate_passed AND l.gate_basis = 'asset_scale'
)
UPDATE derived.llm_da t
   SET gate_passed = false, gate_basis = 'timeseries',
       gate_ratio = llm.da_won / ref.da
  FROM llm
  JOIN LATERAL (
        SELECT m.da FROM derived.calc_metrics m
         WHERE m.corp_code = llm.corp_code AND m.reprt_code = '11011'
           AND m.da_source = 'fca' AND m.da > 0
           AND abs(m.bsns_year - llm.bsns_year) = 1
         ORDER BY m.bsns_year DESC, (m.fs_div = 'CFS') DESC
         LIMIT 1) ref ON true
 WHERE t.rcept_no = llm.rcept_no
   AND llm.da_won / ref.da NOT BETWEEN %s AND %s
"""

# ② 분기 — 연간 기준 교차검증. 기준 선택이 파라미터로 갈린다:
#    basis='annual_fca' 는 calc_metrics 의 fca 연간, 'annual_llm' 은 게이트 통과 LLM 연간
_GATE_QUARTER_TMPL = """
WITH llm AS (
    SELECT l.rcept_no, l.corp_code, l.bsns_year, coalesce(l.fs_div, 'CFS') AS want_fs,
           {da_won} AS da_won,
           CASE l.reprt_code WHEN '11013' THEN 0.25 WHEN '11012' THEN 0.5
                             WHEN '11014' THEN 0.75 END AS factor
      FROM derived.llm_da l
     WHERE l.parse_status = 'done' AND l.gate_passed IS NULL
       AND l.reprt_code IN ('11013', '11012', '11014')
)
UPDATE derived.llm_da t
   SET gate_ratio = llm.da_won / (ref.annual_won * llm.factor),
       gate_passed = (llm.da_won / (ref.annual_won * llm.factor)) BETWEEN %s AND %s,
       gate_basis = '{basis}'
  FROM llm
  JOIN LATERAL ({ref_sql}) ref ON true
 WHERE t.rcept_no = llm.rcept_no AND llm.da_won > 0 AND ref.annual_won > 0
"""

GATE_QUARTER_VS_FCA = _GATE_QUARTER_TMPL.format(
    da_won = _DA_WON, basis = "annual_fca",
    ref_sql = """
        SELECT m.da::numeric AS annual_won FROM derived.calc_metrics m
         WHERE m.corp_code = llm.corp_code AND m.bsns_year = llm.bsns_year
           AND m.reprt_code = '11011' AND m.da_source = 'fca' AND m.da > 0
         ORDER BY (m.fs_div = llm.want_fs) DESC, (m.fs_div = 'CFS') DESC
         LIMIT 1""")

GATE_QUARTER_VS_LLM = _GATE_QUARTER_TMPL.format(
    da_won = _DA_WON, basis = "annual_llm",
    ref_sql = """
        SELECT (coalesce(a.da_ppe,0) + coalesce(a.da_intang,0)
                + coalesce(a.da_rou,0) + coalesce(a.da_invprop,0))
               * CASE a.unit WHEN '천원' THEN 1000 WHEN '백만원' THEN 1000000 ELSE 1 END
               AS annual_won
          FROM derived.llm_da a
         WHERE a.corp_code = llm.corp_code AND a.bsns_year = llm.bsns_year
           AND a.reprt_code = '11011' AND a.parse_status = 'done' AND a.gate_passed
         ORDER BY (a.fs_div = llm.want_fs) DESC
         LIMIT 1""")

COVERAGE = """
SELECT coalesce(da_source, '산출불가') AS 경로, count(*) AS 행수,
       count(*) FILTER (WHERE ebitda_op IS NOT NULL) AS ebitda_가능
  FROM derived.calc_metrics
 GROUP BY 1 ORDER BY 2 DESC
"""

# summarize 확장용 — 파생 컬럼별 채움 현황 (전체 대비 몇 행이 채워졌는가)
CALC_SUMMARY = """
SELECT count(*), count(DISTINCT corp_code),
       min(bsns_year), max(bsns_year),
       count(revenue), count(ebit_op), count(capex),
       count(net_debt_incl), count(da), count(ebitda_op), count(nci)
  FROM derived.calc_metrics
"""

# summarize 확장용 — LLM 깔때기 (대상 → 파싱 → 게이트)
LLM_FUNNEL = """
SELECT count(*),
       count(*) FILTER (WHERE parse_status = 'done'),
       count(*) FILTER (WHERE parse_status = 'no_table'),
       count(*) FILTER (WHERE parse_status = 'failed'),
       count(*) FILTER (WHERE parse_status = 'pending'),
       count(*) FILTER (WHERE gate_passed),
       count(*) FILTER (WHERE gate_passed = false),
       count(*) FILTER (WHERE parse_status = 'done' AND gate_passed IS NULL)
  FROM derived.llm_da
"""

LLM_STATUS = """
SELECT parse_status, count(*),
       count(*) FILTER (WHERE gate_passed) AS 게이트_통과
  FROM derived.llm_da GROUP BY 1 ORDER BY 1
"""

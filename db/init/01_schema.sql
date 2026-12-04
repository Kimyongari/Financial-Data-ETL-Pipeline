-- =============================================================================
--  DART 웨어하우스 초기 스키마
--
--  이 파일은 dart-postgres 컨테이너의 데이터 디렉터리가 비어 있을 때
--  (= 최초 기동) 한 번만 실행된다. 이후 스키마 변경은 Python 마이그레이션에서
--  관리한다. 여기에 테이블을 계속 추가하지 말 것 — 재실행되지 않는다.
--
--  현재 범위
--    dart.company        ← 기업개황         company.json   (DS001 / 2019002)
--    dart.report_meta    ← 공시검색         list.json      (DS001 / 2019001)
--    dart.report_origin  ← 공시서류원본파일  document.xml   (DS001 / 2019003)
--    dart.corp_list      ← 고유번호 전문     corpCode.xml   (DS001 / 2019018)
--    dart.fin_stmt       ← 전체 재무제표     fnlttSinglAcntAll.json (DS003 / 2019020)
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS dart;

COMMENT ON SCHEMA dart IS 'OpenDART 원본 미러 계층. 파생·계산 데이터는 별 스키마로 분리한다';


-- ─────────────────────────────────────────────────────────────────────────────
--  dart.company  ←  OpenDART 기업개요 (company.json)
--
--  컬럼명은 OpenDART 응답키를 그대로 쓴다 — 같은 개념에 다른 이름을 만들기
--  시작하면 조인마다 사전이 필요해진다. 규칙 하나만 지킨다.
--
--  주의 · 적재 시 빈 문자열을 NULL 로 바꿔야 한다. OpenDART 는 값이 없을 때
--        null 이 아니라 "" 를 반환한다. char(n) 에 "" 가 들어가면 공백으로
--        패딩되어 NULL 검사를 통과해 버린다.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE dart.company (
    corp_code      char(8)     PRIMARY KEY,
    corp_name      text        NOT NULL,
    corp_name_eng  text,
    stock_name     text,
    stock_code     char(6),
    ceo_nm         text,
    corp_cls       char(1),
    jurir_no       char(13),
    bizr_no        char(10),
    adres          text,
    hm_url         text,
    ir_url         text,
    phn_no         text,
    fax_no         text,
    induty_code    text,
    est_dt         date,
    acc_mt         char(2),

    -- 적재 추적. 의미가 다른 값(결산기준일 vs 적재 시각)은 컬럼을 나눈다.
    fetched_at     timestamptz NOT NULL DEFAULT now(),
    updated_at     timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT company_corp_code_ck  CHECK (corp_code ~ '^\d{8}$'),
    CONSTRAINT company_corp_cls_ck   CHECK (corp_cls IN ('Y', 'K', 'N', 'E')),
    CONSTRAINT company_stock_code_ck CHECK (stock_code IS NULL OR stock_code ~ '^\d{6}$'),
    CONSTRAINT company_acc_mt_ck     CHECK (acc_mt IS NULL OR acc_mt ~ '^(0[1-9]|1[0-2])$')
);

-- 상장사만 조회하는 패턴이 잦다. 부분 인덱스로 크기를 줄인다.
CREATE INDEX company_stock_code_idx ON dart.company (stock_code)
    WHERE stock_code IS NOT NULL;

-- 업종별 스크리닝용
CREATE INDEX company_induty_code_idx ON dart.company (induty_code)
    WHERE induty_code IS NOT NULL;

COMMENT ON TABLE  dart.company IS
    'OpenDART company.json 미러. 응답 17필드 전부 원본 키 이름 그대로 보존';

COMMENT ON COLUMN dart.company.corp_code     IS 'corp_code · 고유번호(8자)';
COMMENT ON COLUMN dart.company.corp_name     IS 'corp_name · 정식회사명칭';
COMMENT ON COLUMN dart.company.corp_name_eng IS 'corp_name_eng · 영문정식회사명칭';
COMMENT ON COLUMN dart.company.stock_name    IS 'stock_name · 종목명(상장사) 또는 약식명칭(기타법인)';
COMMENT ON COLUMN dart.company.stock_code    IS 'stock_code · 상장회사 종목코드(6자). 비상장은 NULL';
COMMENT ON COLUMN dart.company.ceo_nm        IS 'ceo_nm · 대표자명. 공동대표는 쉼표로 이어진다';
COMMENT ON COLUMN dart.company.corp_cls      IS 'corp_cls · 법인구분 Y(유가) K(코스닥) N(코넥스) E(기타)';
COMMENT ON COLUMN dart.company.jurir_no      IS 'jurir_no · 법인등록번호(13자)';
COMMENT ON COLUMN dart.company.bizr_no       IS 'bizr_no · 사업자등록번호(10자)';
COMMENT ON COLUMN dart.company.adres         IS 'adres · 주소';
COMMENT ON COLUMN dart.company.hm_url        IS 'hm_url · 홈페이지';
COMMENT ON COLUMN dart.company.ir_url        IS 'ir_url · IR홈페이지';
COMMENT ON COLUMN dart.company.phn_no        IS 'phn_no · 전화번호';
COMMENT ON COLUMN dart.company.fax_no        IS 'fax_no · 팩스번호';
COMMENT ON COLUMN dart.company.induty_code   IS
    'induty_code · 업종코드(KSIC). 원칙은 5자리지만 실제로 2~5자가 섞여 오므로 '
    'char(5) 로 고정하지 않았다. 분류 단계 정규화는 적재 후 별도 처리(감사 F-13)';
COMMENT ON COLUMN dart.company.est_dt        IS 'est_dt · 설립일';
COMMENT ON COLUMN dart.company.acc_mt        IS 'acc_mt · 결산월(01~12). 12월 결산이 아닌 회사가 있다';
COMMENT ON COLUMN dart.company.fetched_at    IS 'API 최초 수집 시각';
COMMENT ON COLUMN dart.company.updated_at    IS 'API 재수집으로 갱신된 시각';


-- updated_at 자동 갱신
CREATE OR REPLACE FUNCTION dart.touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER company_touch_updated_at
    BEFORE UPDATE ON dart.company
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ─────────────────────────────────────────────────────────────────────────────
--  dart.report_meta  ←  OpenDART 공시검색 (list.json)
--
--  응답 9필드를 원본 키 이름 그대로 보존한다. 이 테이블이 뒤 단계 전부의
--  인덱스가 된다 — 원문(document.xml)은 rcept_no 가 유일한 인자이므로
--  이게 없으면 무엇을 받을지 알 수 없다.
--
--  실측 확인 사항 (2026-08-21, OpenDART 개발가이드 + 실호출)
--    * corp_code 를 주면 검색기간 제한이 없다. 없으면 3개월로 제한된다
--      (status 100 "corp_code가 없는 경우 검색기간은 3개월만 가능합니다")
--    * pblntf_detail_ty 는 pblntf_ty 와 함께 주면 무시된다. 단독으로 줘야 동작
--    * last_reprt_at=Y 는 정정 전 원본을 제외한다 (실측 27건 vs N 31건)
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE dart.report_meta (
    -- ── list.json 응답 9필드 (원본 키 이름 그대로) ──
    rcept_no        char(14)    PRIMARY KEY,
    corp_code       char(8)     NOT NULL,
    corp_cls        char(1),
    corp_name       text        NOT NULL,
    stock_code      char(6),
    report_nm       text        NOT NULL,
    flr_nm          text,
    rcept_dt        date        NOT NULL,
    rm              text,

    -- ── 조회 조건 기록 ──
    --  report_nm 을 파싱해 보고서 종류를 추정하면 틀린다. 비12월 결산사(실측
    --  141곳)는 사업보고서가 3개월마다 나오고 괄호 안 월이 종류를 알려주지
    --  않는다. 예: 리츠 "사업보고서 (2026.04)" / "사업보고서 (2026.01)".
    --  그래서 pblntf_detail_ty 로 종류별로 나눠 조회하고, 무엇으로 받았는지를
    --  여기에 남긴다. 추정이 아니라 사실로 남는다.
    pblntf_detail_ty char(4)    CHECK (pblntf_detail_ty IN ('A001', 'A002', 'A003')),

    -- 재무 API(fnlttSinglAcntAll) 조회 키. 적재기가 pblntf_detail_ty 와
    -- company.acc_mt 로 계산해 채운다. report_nm 파싱으로 채우지 말 것.
    reprt_code      char(5)     CHECK (reprt_code IN ('11011', '11012', '11013', '11014')),
    bsns_year       smallint,

    -- 정정 여부. rm 은 조합문자라 '정' 포함 여부로 판정한다.
    -- 잘라 저장하면 정정 이력이 사라지므로 원본 조합문자를 그대로 두고 파생만 만든다.
    --
    -- coalesce 가 반드시 필요하다. rm 은 대부분 NULL 이고(적재기가 '' → None 으로
    -- 바꾼다), `NULL LIKE '%정%'` 는 false 가 아니라 NULL 이다. 그러면
    -- `WHERE is_amended` 와 `WHERE NOT is_amended` 어느 쪽에도 안 걸려 행이
    -- 조용히 사라진다. 실측으로 6행 중 1행이 양쪽 필터에서 빠졌다.
    is_amended      boolean     NOT NULL
                    GENERATED ALWAYS AS (coalesce(rm, '') LIKE '%정%') STORED,

    -- ── 하위 단계 수집 상태 ──
    --  "시도했는데 없음(status 013)"과 "아직 시도 안 함"을 구분하지 않으면
    --  재수집 대상을 특정할 수 없고, 누락이 생겨도 원인을 밝힐 수 없다.
    doc_status      text        NOT NULL DEFAULT 'pending'
        CHECK (doc_status IN ('pending', 'done', 'not_available', 'failed')),
    fin_status      text        NOT NULL DEFAULT 'pending'
        CHECK (fin_status IN ('pending', 'done', 'not_available', 'failed')),
    doc_err         text,
    fin_err         text,

    fetched_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT report_meta_rcept_no_ck   CHECK (rcept_no ~ '^\d{14}$'),
    CONSTRAINT report_meta_corp_code_ck  CHECK (corp_code ~ '^\d{8}$'),
    CONSTRAINT report_meta_corp_cls_ck   CHECK (corp_cls IS NULL OR corp_cls IN ('Y', 'K', 'N', 'E')),
    CONSTRAINT report_meta_stock_code_ck CHECK (stock_code IS NULL OR stock_code ~ '^\d{6}$'),
    -- 접수번호 앞 8자리와 접수일자가 다른 경우가 실존한다.
    -- 접수 후 며칠 뒤 확정되는 건들이므로 동등 비교로 묶지 않는다.
    CONSTRAINT report_meta_bsns_year_ck  CHECK (bsns_year IS NULL OR bsns_year BETWEEN 1990 AND 2100)
);

-- 회사별 시계열 조회
CREATE INDEX report_meta_corp_dt_idx ON dart.report_meta (corp_code, rcept_dt DESC);
-- 기간 단위 증분 수집
CREATE INDEX report_meta_rcept_dt_idx ON dart.report_meta (rcept_dt);
-- 재무 조회 키
CREATE INDEX report_meta_fin_key_idx ON dart.report_meta (corp_code, bsns_year, reprt_code)
    WHERE reprt_code IS NOT NULL;
-- 미수집 대상만 빠르게 찾는다 (부분 인덱스라 done 이 늘어도 커지지 않는다)
CREATE INDEX report_meta_doc_pending_idx ON dart.report_meta (rcept_no) WHERE doc_status <> 'done';
CREATE INDEX report_meta_fin_pending_idx ON dart.report_meta (rcept_no) WHERE fin_status <> 'done';

COMMENT ON TABLE dart.report_meta IS
    'OpenDART list.json 미러. 응답 9필드 원본 키 이름 그대로 + 조회조건·수집상태';

COMMENT ON COLUMN dart.report_meta.rcept_no         IS 'rcept_no · 접수번호(14자). 원문·재무 조회의 키';
COMMENT ON COLUMN dart.report_meta.corp_code        IS 'corp_code · 고유번호(8자)';
COMMENT ON COLUMN dart.report_meta.corp_cls         IS 'corp_cls · 법인구분 Y(유가) K(코스닥) N(코넥스) E(기타)';
COMMENT ON COLUMN dart.report_meta.corp_name        IS 'corp_name · 종목명 또는 법인명';
COMMENT ON COLUMN dart.report_meta.stock_code       IS 'stock_code · 상장회사 종목코드(6자)';
COMMENT ON COLUMN dart.report_meta.report_nm        IS
    'report_nm · 보고서명. 예 "사업보고서 (2024.12)", "[기재정정]사업보고서 (2026.01)". '
    '괄호 안은 결산기말이지 분기가 아니다 — 종류 판정에 쓰지 말 것';
COMMENT ON COLUMN dart.report_meta.flr_nm           IS
    'flr_nm · 공시제출인명. 정기보고서에서는 corp_name 과 같다(실측 100% 일치)';
COMMENT ON COLUMN dart.report_meta.rcept_dt         IS 'rcept_dt · 접수일자';
COMMENT ON COLUMN dart.report_meta.rm               IS
    'rm · 비고. 조합문자 그대로 저장한다 (유/코/채/넥/공/연/정/철). 예 "정연". 절대 자르지 말 것';
COMMENT ON COLUMN dart.report_meta.pblntf_detail_ty IS
    '이 행을 받아온 조회 조건. A001 사업보고서 / A002 반기보고서 / A003 분기보고서';
COMMENT ON COLUMN dart.report_meta.reprt_code       IS
    '재무 API 조회용. 11011 사업 / 11012 반기 / 11013 1분기 / 11014 3분기. '
    'A003(분기)은 1Q·3Q 구분이 필요해 acc_mt 로 계산한다';
COMMENT ON COLUMN dart.report_meta.bsns_year        IS '사업연도. 적재기가 계산해 채운다';
COMMENT ON COLUMN dart.report_meta.is_amended       IS 'rm 에 "정"(정정신고 있음) 포함 여부 — 생성 컬럼';
COMMENT ON COLUMN dart.report_meta.doc_status       IS
    '원문 수집 상태. not_available = API 가 013(데이터 없음)을 준 것이라 재시도 금지';
COMMENT ON COLUMN dart.report_meta.fin_status       IS
    '재무 수집 상태. 리츠 등 특수법인은 4개 보고서코드 모두 013 이 정상이다(실측)';
COMMENT ON COLUMN dart.report_meta.doc_err          IS '원문 수집 실패 사유 (doc_status=failed 일 때)';
COMMENT ON COLUMN dart.report_meta.fin_err          IS '재무 수집 실패 사유 (fin_status=failed 일 때)';
COMMENT ON COLUMN dart.report_meta.fetched_at       IS 'API 최초 수집 시각';
COMMENT ON COLUMN dart.report_meta.updated_at       IS 'API 재수집으로 갱신된 시각';

CREATE TRIGGER report_meta_touch_updated_at
    BEFORE UPDATE ON dart.report_meta
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ─────────────────────────────────────────────────────────────────────────────
--  dart.report_origin  ←  OpenDART 공시서류원본파일 (document.xml)
--
--  이 엔드포인트는 이름과 달리 XML 이 아니라 **ZIP** 을 돌려준다. 안에
--  {rcept_no}.xml 한 개가 들어 있고, 압축을 풀어 텍스트로 저장한다.
--
--  실측 (2026-08-21, 삼성전자 2026 반기보고서 rcept_no=20260814003699)
--    ZIP 526,304 bytes  →  XML 6,782,678 bytes  (약 13배)
--    선언 encoding="utf-8", 실제로도 utf-8 (euc-kr/cp949 디코딩 실패)
--
--  대규모 적재 실측 (43,430건 표본)
--    원문 총량 약 76GB → TOAST 13GB, 압축률 17.2% (pglz 기준)
--    표본 352건 전부 </DOCUMENT> 로 끝나고 치환문자(U+FFFD) 0건 — 적재 깨끗함
--
--  ZIP 그대로 bytea 로 넣는 방법도 있지만 text + TOAST 가 낫다. 압축률이
--  비슷하면서 SQL 에서 바로 텍스트 검색·파싱이 된다.
-- ─────────────────────────────────────────────────────────────────────────────
CREATE TABLE dart.report_origin (
    rcept_no    char(14)    PRIMARY KEY REFERENCES dart.report_meta (rcept_no),
    rcept_dt    date        NOT NULL,
    report_nm   text        NOT NULL,
    file_cts    text        NOT NULL,

    fetched_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- file_cts 는 건당 평균 1.7MB, 최대 16MB 다. TOAST 로 나가는 게 정상이고
-- 그래야 한다. EXTENDED(=x) 는 압축 후 out-of-line 저장을 뜻한다.
ALTER TABLE dart.report_origin ALTER COLUMN file_cts SET STORAGE EXTENDED;
-- lz4 는 pglz 보다 빠르고 압축률은 비슷하다. 컨테이너에
-- default_toast_compression=lz4 를 걸어 뒀지만 컬럼에도 명시해 둔다.
ALTER TABLE dart.report_origin ALTER COLUMN file_cts SET COMPRESSION lz4;

CREATE INDEX report_origin_rcept_dt_idx ON dart.report_origin (rcept_dt);

COMMENT ON TABLE dart.report_origin IS
    'OpenDART document.xml 원문. ZIP 을 풀어 XML 텍스트로 저장한다';

COMMENT ON COLUMN dart.report_origin.rcept_no   IS 'rcept_no · 접수번호. document.xml 의 유일한 요청 인자';
COMMENT ON COLUMN dart.report_origin.rcept_dt   IS
    '접수일자. dart.report_meta.rcept_dt 와 중복이지만 원문만 조회할 때 조인을 피하려고 둔다';
COMMENT ON COLUMN dart.report_origin.report_nm  IS
    '보고서명. dart.report_meta.report_nm 을 그대로 복사한다 — rcept_dt 와 같은 이유로 '
    '조인 없이 원문을 식별하려고 둔 비정규화 컬럼. '
    'ZIP 안 파일명({rcept_no}.xml)은 rcept_no 에서 파생되므로 저장하지 않는다';
COMMENT ON COLUMN dart.report_origin.file_cts   IS
    'DART XML 원문 전체(dart3.xsd). ZIP 해제 후 utf-8 디코딩한 텍스트. '
    '읽을 때는 db.stream(batch=10~50) 으로 — 기본 batch=1000 이면 1.7GB 를 한 번에 받는다';
COMMENT ON COLUMN dart.report_origin.fetched_at IS '원문 최초 수집 시각';
COMMENT ON COLUMN dart.report_origin.updated_at IS '원문 재수집으로 갱신된 시각';

CREATE TRIGGER report_origin_touch_updated_at
    BEFORE UPDATE ON dart.report_origin
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ─────────────────────────────────────────────────────────────────────────────
--  dart.corp_list  ←  OpenDART 고유번호 전문 (corpCode.xml)
--
--  DART 에 등록된 **전체 법인**(비상장 포함, 약 11.9만)의 corp_code ↔ 이름
--  매핑. dart.company 는 상장사 개황만 담으므로, 비상장사 이름을 찾을 때는
--  이 테이블을 본다. corpCode.xml 1콜이 전문을 주므로 API 비용은 없다
--  (dart_company_daily 가 이미 받는 응답을 재활용한다).
--
--  동기화 방식 — 매 실행 전문 스냅샷과 diff:
--    * 신규        → INSERT
--    * 값 변경     → UPDATE (변화 없는 행은 건드리지 않는다 — dead tuple 방지)
--    * 전문에서 사라짐 → deleted_at 마킹 (소프트 삭제. 언제 사라졌는지가 정보다)
--    * 재등장      → deleted_at 해제
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE dart.corp_list (
    corp_code   char(8)     PRIMARY KEY
                CHECK (corp_code ~ '^[0-9]{8}$'),
    corp_name   text        NOT NULL,
    stock_code  char(6)     CHECK (stock_code ~ '^[0-9]{6}$'),
    modify_date date,

    -- corpCode.xml 전문에서 사라진 시점. NULL = 현재 전문에 존재.
    -- 행을 DELETE 하지 않는 이유: report_meta 의 corp_code 가 여기 조인될 수
    -- 있고, "언제부터 안 보이는가"가 해산·등록말소 추정의 근거가 된다.
    deleted_at  timestamptz,

    fetched_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);

COMMENT ON TABLE dart.corp_list IS
    'corpCode.xml 전문 미러 — DART 등록 전체 법인(비상장 포함)의 코드-이름 매핑. '
    '매 실행 스냅샷 diff 로 동기화, 사라진 법인은 deleted_at 마킹';
COMMENT ON COLUMN dart.corp_list.corp_code   IS 'DART 고유번호 8자리 (PK)';
COMMENT ON COLUMN dart.corp_list.corp_name   IS '정식 법인명';
COMMENT ON COLUMN dart.corp_list.stock_code  IS '종목코드 6자리. NULL = 비상장 (전문의 약 96.7%)';
COMMENT ON COLUMN dart.corp_list.modify_date IS 'corpCode.xml 이 알려주는 법인개황 최종변경일';
COMMENT ON COLUMN dart.corp_list.deleted_at  IS '전문에서 사라진 시점. NULL = 현존. 재등장하면 다시 NULL';
COMMENT ON COLUMN dart.corp_list.fetched_at  IS '이 행 최초 수집 시각';
COMMENT ON COLUMN dart.corp_list.updated_at  IS '마지막 변경 시각 (트리거 자동, 변화 없는 실행은 갱신 안 됨)';

-- 이름으로 찾을 때 (연관 법인명 검색 등)
CREATE INDEX corp_list_corp_name_idx ON dart.corp_list (corp_name);
-- 상장사만 볼 때 — 대부분 NULL 이라 partial 이 크기 이득이 크다
CREATE INDEX corp_list_stock_code_idx ON dart.corp_list (stock_code)
    WHERE stock_code IS NOT NULL;

CREATE TRIGGER corp_list_touch_updated_at
    BEFORE UPDATE ON dart.corp_list
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ─────────────────────────────────────────────────────────────────────────────
--  dart.fin_stmt  ←  OpenDART 단일회사 전체 재무제표 (fnlttSinglAcntAll.json)
--
--  세로형(계정당 1행) — 계정 목록이 회사마다 달라 가로형은 불가능하고,
--  API 응답 자체가 이 모양이다. 한 행 안에 당기/전기/전전기 금액이 나란히 온다.
--
--  복합 PK 9컬럼이 이 테이블의 핵심이다. 하나라도 빼면 실측으로 깨진다:
--    * fs_div          응답에 없어 적재기가 태깅. 없으면 개별/연결 92종 키 충돌
--    * account_nm      account_id 가 '-표준계정코드 미사용-' 인 행이 실존
--    * account_detail  자본변동표(SCE)가 자본 구성요소별로 같은 계정을 반복.
--                      키에서 빼면 가짜 중복 66.9만 그룹이 생긴다 (실측).
--    * ord             같은 이름·같은 detail 의 줄이 손익계산서에 여러 위치로
--                      실존한다 (00109693: 중단영업손익이 ord 13/18/21 에 금액이
--                      다르게 3번). ord 없인 8키 중복 27종 (실측).
--
--  rcept_no 에 FK 를 걸지 않는 이유: 부분 백필·정정 보고서 상황에서 재무 수집이
--  메타보다 먼저 돌 수 있다. company↔report_meta 와 같은 '적재 순서 독립' 원칙.
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE dart.fin_stmt (
    corp_code       char(8)     NOT NULL
                    CHECK (corp_code ~ '^[0-9]{8}$'),
    bsns_year       smallint    NOT NULL
                    CHECK (bsns_year BETWEEN 2015 AND 2100),
    reprt_code      char(5)     NOT NULL
                    CHECK (reprt_code IN ('11011', '11012', '11013', '11014')),
    fs_div          char(3)     NOT NULL
                    CHECK (fs_div IN ('OFS', 'CFS')),
    sj_div          text        NOT NULL
                    CHECK (sj_div IN ('BS', 'IS', 'CIS', 'CF', 'SCE')),
    account_id      text        NOT NULL,
    account_nm      text        NOT NULL,
    account_detail  text        NOT NULL,

    rcept_no        char(14)    NOT NULL,
    sj_nm           text,
    thstrm_nm       text,
    thstrm_amount   numeric,
    thstrm_add_amount numeric,
    frmtrm_nm       text,
    frmtrm_amount   numeric,
    frmtrm_q_nm     text,
    frmtrm_q_amount numeric,
    frmtrm_add_amount numeric,
    bfefrmtrm_nm    text,
    bfefrmtrm_amount numeric,
    ord             integer     NOT NULL,
    currency        text,

    fetched_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div,
                 sj_div, account_id, account_nm, account_detail, ord)
);

COMMENT ON TABLE dart.fin_stmt IS
    'fnlttSinglAcntAll 미러 — 계정당 1행(세로형). 복합 PK 9컬럼이 유일성을 강제한다. '
    '예상 규모: 상장사 3,200곳 × 7년 ≈ 1,500만~2,000만 행';
COMMENT ON COLUMN dart.fin_stmt.corp_code      IS 'DART 고유번호 (PK 1/9)';
COMMENT ON COLUMN dart.fin_stmt.bsns_year      IS '사업연도 (PK 2/9)';
COMMENT ON COLUMN dart.fin_stmt.reprt_code     IS '보고서: 11011 사업 / 11012 반기 / 11013 1분기 / 11014 3분기 (PK 3/9)';
COMMENT ON COLUMN dart.fin_stmt.fs_div         IS 'OFS 개별 / CFS 연결 (PK 4/9). 응답에 없어 적재기가 요청 파라미터로 태깅한다';
COMMENT ON COLUMN dart.fin_stmt.sj_div         IS '재무제표 구분: BS 재무상태표 / IS 손익 / CIS 포괄손익 / CF 현금흐름 / SCE 자본변동표 (PK 5/9)';
COMMENT ON COLUMN dart.fin_stmt.account_id     IS 'IFRS 표준계정코드. ''-표준계정코드 미사용-'' 인 행이 실존한다 (PK 6/9)';
COMMENT ON COLUMN dart.fin_stmt.account_nm     IS '계정명. account_id 미사용 행의 실질 식별자 (PK 7/9)';
COMMENT ON COLUMN dart.fin_stmt.account_detail IS '계정 상세 — 자본변동표의 자본 구성요소 축. 빈값→NULL 공통 규칙의 예외: '
    'PK 일부라 NULL 불가, 응답의 ''-''(구분 없음)를 그대로 저장한다 (PK 8/9)';
COMMENT ON COLUMN dart.fin_stmt.rcept_no       IS '이 값의 출처 보고서 접수번호. FK 아님(적재 순서 독립) — 인덱스만';
COMMENT ON COLUMN dart.fin_stmt.sj_nm          IS '재무제표명 (예: 재무상태표)';
COMMENT ON COLUMN dart.fin_stmt.thstrm_nm      IS '당기 라벨 (예: 제 56 기)';
COMMENT ON COLUMN dart.fin_stmt.thstrm_amount  IS '당기 금액. API 는 쉼표 문자열로 준다 — 적재기가 numeric 으로 파싱';
COMMENT ON COLUMN dart.fin_stmt.thstrm_add_amount IS '당기 누적 금액 (분기 손익계산서에만 옴)';
COMMENT ON COLUMN dart.fin_stmt.frmtrm_nm      IS '전기 라벨';
COMMENT ON COLUMN dart.fin_stmt.frmtrm_amount  IS '전기 금액 — 이후 보고서에서 재작성될 수 있어 보고서별 값이 다를 수 있다';
COMMENT ON COLUMN dart.fin_stmt.frmtrm_q_nm    IS '전기 동일분기 라벨 (분기 보고서용)';
COMMENT ON COLUMN dart.fin_stmt.frmtrm_q_amount IS '전기 동일분기 금액';
COMMENT ON COLUMN dart.fin_stmt.frmtrm_add_amount IS '전기 누적 금액';
COMMENT ON COLUMN dart.fin_stmt.bfefrmtrm_nm   IS '전전기 라벨 (사업보고서에만 옴)';
COMMENT ON COLUMN dart.fin_stmt.bfefrmtrm_amount IS '전전기 금액';
COMMENT ON COLUMN dart.fin_stmt.ord            IS '재무제표 안 표시 순서 (PK 9/9) — 같은 이름·detail 의 줄이 여러 위치에 실존해 키에 필요하다';
COMMENT ON COLUMN dart.fin_stmt.currency       IS '통화 (KRW 등)';
COMMENT ON COLUMN dart.fin_stmt.fetched_at     IS '이 행 최초 수집 시각';
COMMENT ON COLUMN dart.fin_stmt.updated_at     IS '마지막 변경 시각 (트리거 자동)';

-- 보고서 → 계정 행 역참조 (원문·메타와 이어붙일 때)
CREATE INDEX fin_stmt_rcept_no_idx ON dart.fin_stmt (rcept_no);

CREATE TRIGGER fin_stmt_touch_updated_at
    BEFORE UPDATE ON dart.fin_stmt
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- =============================================================================
--  derived 스키마 — dart 원본에서 계산·파싱으로 만드는 파생 계층
--
--  dart 와 분리하는 이유: 원본은 "지워도 다시 받으면 됨", 파생은 "산식이
--  바뀌면 재계산"으로 성격이 다르다. 이 경계가 섞이면 되돌리기 어렵다.
--  감가상각 채움 방식: docs/da-pipeline.md
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS derived;

COMMENT ON SCHEMA derived IS
    'dart 원본에서 계산·LLM 파싱으로 만드는 파생 계층. 원본은 절대 여기 두지 않는다';


-- ─────────────────────────────────────────────────────────────────────────────
--  derived.calc_metrics  ←  dart.fin_stmt (계산 파생지표)
--
--  소비자(밸류에이션 등)가 읽는 유일한 파생 테이블. SQL 로 전량 재생성 가능.
--  연간(11011)도 같은 테이블의 행 — 연간 전용 테이블은 만들지 않는다.
--  LTM·순수 분기 차분·EV 는 저장하지 않는다 (조회 시 계산).
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE derived.calc_metrics (
    corp_code       char(8)     NOT NULL CHECK (corp_code ~ '^[0-9]{8}$'),
    bsns_year       smallint    NOT NULL CHECK (bsns_year BETWEEN 2015 AND 2100),
    reprt_code      char(5)     NOT NULL CHECK (reprt_code IN ('11011','11012','11013','11014')),
    fs_div          char(3)     NOT NULL CHECK (fs_div IN ('OFS','CFS')),

    -- 손익 (누적 기준 — API 가 주는 그대로)
    revenue         numeric,
    net_income      numeric,
    ebit_op         numeric,

    -- 현금흐름표
    capex           numeric,
    net_capex       numeric,

    -- 재무상태표 (시점 잔액)
    debt            numeric,
    cash            numeric,
    other_fin_liab  numeric,
    net_debt        numeric,
    net_debt_incl   numeric,

    -- 감가상각 (경로: fca → llm → diff → approx)
    da              numeric,
    da_source       text        CHECK (da_source IN ('fca','llm','diff','approx')),

    ebitda_op       numeric,
    nci             numeric,

    built_at        timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div)
);

COMMENT ON TABLE derived.calc_metrics IS
    'fin_stmt 에서 계산한 분기 파생지표 (연간 포함). SQL 로 전량 재생성 가능 — '
    '산식·화이트리스트는 derived/sql.py, 감가상각 채움은 docs/da-pipeline.md';
COMMENT ON COLUMN derived.calc_metrics.corp_code      IS '어느 회사 (PK 1/4). 이름은 corp_list 조인';
COMMENT ON COLUMN derived.calc_metrics.bsns_year      IS '사업연도 (PK 2/4)';
COMMENT ON COLUMN derived.calc_metrics.reprt_code     IS '11011 연간 / 11012 반기 / 11013 1Q / 11014 3Q (PK 3/4)';
COMMENT ON COLUMN derived.calc_metrics.fs_div         IS '연결 CFS / 별도 OFS (PK 4/4). 소비 쿼리는 연결 우선 폴백으로 한 기준만 쓸 것';
COMMENT ON COLUMN derived.calc_metrics.revenue        IS '매출 (누적). 오태깅 대응 COALESCE 체인으로 산출';
COMMENT ON COLUMN derived.calc_metrics.net_income     IS '순이익 (누적)';
COMMENT ON COLUMN derived.calc_metrics.ebit_op        IS '영업이익 (누적) — EBIT 확정 정의';
COMMENT ON COLUMN derived.calc_metrics.capex          IS '유형취득 + 무형취득 (누적)';
COMMENT ON COLUMN derived.calc_metrics.net_capex      IS 'capex − 유형처분';
COMMENT ON COLUMN derived.calc_metrics.debt           IS '이자발생부채 잔액 (차입·사채 + 리스부채)';
COMMENT ON COLUMN derived.calc_metrics.cash           IS '현금및현금성 + 단기예치 잔액';
COMMENT ON COLUMN derived.calc_metrics.other_fin_liab IS '기타금융부채 잔액 — 리스를 여기 묻는 기업 대응';
COMMENT ON COLUMN derived.calc_metrics.net_debt       IS 'debt − cash';
COMMENT ON COLUMN derived.calc_metrics.net_debt_incl  IS '확정 순차입금 = net_debt + other_fin_liab (보수적 기본값)';
COMMENT ON COLUMN derived.calc_metrics.da             IS '감가상각+상각 (누적). NULL = 산출 불가 — 0 간주 금지';
COMMENT ON COLUMN derived.calc_metrics.da_source      IS 'fca(CF 계정, 결정적) / llm(원문 파싱) / diff(같은 해 fca 누적 앵커 차감·비례) / approx(연간 프로레이트)';
COMMENT ON COLUMN derived.calc_metrics.ebitda_op      IS '확정 EBITDA = ebit_op + da';
COMMENT ON COLUMN derived.calc_metrics.nci            IS '비지배지분 잔액 (EV 입력용)';
COMMENT ON COLUMN derived.calc_metrics.built_at       IS '행 최초 생성(seed) 시각';
COMMENT ON COLUMN derived.calc_metrics.updated_at     IS '마지막 채움 시각 (트리거 자동)';

CREATE TRIGGER calc_metrics_touch_updated_at
    BEFORE UPDATE ON derived.calc_metrics
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ─────────────────────────────────────────────────────────────────────────────
--  derived.llm_da  ←  dart.report_origin (LLM 감가상각 추출)
--
--  CF 표에 감가상각 세부를 안 쓰는 회사(분기당 다수)의 보완 경로.
--  LLM 산출물은 재계산이 비싸다 — 증분만 추가, 일괄 삭제 금지.
--  게이트(연간 대비 ÷4·÷2·×¾ 교차검증) 통과분만 calc_metrics.da 에 반영된다.
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE derived.llm_da (
    rcept_no        char(14)    NOT NULL,

    -- calc_metrics 로 연결하는 키 (report_meta 역채움에서 가져옴)
    corp_code       char(8)     NOT NULL,
    bsns_year       smallint,
    reprt_code      char(5),
    fs_div          char(3)     NOT NULL CHECK (fs_div IN ('OFS','CFS')),

    -- LLM 이 추출한 4성분 (표에 적힌 숫자 그대로 — 단위 환산 전)
    da_ppe          numeric,
    da_intang       numeric,
    da_rou          numeric,
    da_invprop      numeric,
    unit            text        CHECK (unit IN ('원','천원','백만원')),

    gate_passed     boolean,
    gate_ratio      numeric,
    gate_basis      text        CHECK (gate_basis IN ('asset_scale','annual_fca','annual_llm','timeseries',
                                                      'quarter_scale','all_null')),

    parse_status    text        NOT NULL DEFAULT 'pending'
                    CHECK (parse_status IN ('pending','done','no_table','failed')),
    parse_attempts  smallint    NOT NULL DEFAULT 0,
    parse_err       text,
    src_titles      text,
    model           text,
    parsed_at       timestamptz,

    fetched_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    -- 원문 하나에 연결 주석과 별도 주석이 함께 있다 — 기준마다 한 행
    PRIMARY KEY (rcept_no, fs_div)
);

COMMENT ON TABLE derived.llm_da IS
    '공시 원문 주석의 자산 변동표를 LLM 으로 파싱한 감가상각 4성분. '
    '(원문, 기준) 1건 = 행 1건. gate_passed=true 만 calc_metrics 에 반영';
COMMENT ON COLUMN derived.llm_da.rcept_no     IS '파싱한 원문의 접수번호';
COMMENT ON COLUMN derived.llm_da.corp_code    IS '어느 회사';
COMMENT ON COLUMN derived.llm_da.bsns_year    IS '사업연도 (report_meta 역채움 출처)';
COMMENT ON COLUMN derived.llm_da.reprt_code   IS '보고서 코드';
COMMENT ON COLUMN derived.llm_da.fs_div       IS '읽은 주석의 기준 — CFS 연결주석 / OFS 별도주석 (calc_metrics 행과 같은 기준)';
COMMENT ON COLUMN derived.llm_da.da_ppe       IS '유형자산 감가상각비 (표 원값)';
COMMENT ON COLUMN derived.llm_da.da_intang    IS '무형자산 상각비 (표 원값)';
COMMENT ON COLUMN derived.llm_da.da_rou       IS '사용권자산 상각비 (표 원값)';
COMMENT ON COLUMN derived.llm_da.da_invprop   IS '투자부동산 상각비 (표 원값)';
COMMENT ON COLUMN derived.llm_da.unit         IS '금액 단위 — 원문 표 앞 "(단위: X)" 우선, 없으면 LLM 판단. 원 환산은 반영 단계 SQL 이 한다';
COMMENT ON COLUMN derived.llm_da.gate_passed  IS '연간 대비 산술 게이트 통과 여부. NULL = 게이트 기준 없음(연간 da 부재)';
COMMENT ON COLUMN derived.llm_da.gate_ratio   IS '기대값 대비 실제 비율 (기각 사유 추적)';
COMMENT ON COLUMN derived.llm_da.gate_basis   IS '게이트 판정 근거: asset_scale 자산규모 / annual_fca·annual_llm 연간 대비 / timeseries 시계열 기각 / quarter_scale 분기 자산규모 / all_null 값 없음';
COMMENT ON COLUMN derived.llm_da.parse_status IS 'pending / done / no_table(변동표 못 찾음) / failed';
COMMENT ON COLUMN derived.llm_da.parse_attempts IS 'LLM 파싱 시도 횟수 — 게이트 기각분 재파싱의 상한 판정에 쓴다 (기본 3회)';
COMMENT ON COLUMN derived.llm_da.parse_err    IS '실패 사유';
COMMENT ON COLUMN derived.llm_da.src_titles   IS '값을 뽑은 원문 섹션 제목들 (출처 추적 — 예: 연결주석14. 유형자산(연결))';
COMMENT ON COLUMN derived.llm_da.model        IS '파싱에 쓴 모델 (재현성)';
COMMENT ON COLUMN derived.llm_da.parsed_at    IS 'LLM 호출 시각';
COMMENT ON COLUMN derived.llm_da.fetched_at   IS '대상 등록 시각';
COMMENT ON COLUMN derived.llm_da.updated_at   IS '마지막 변경 시각 (트리거 자동)';

CREATE INDEX llm_da_parse_status_idx ON derived.llm_da (parse_status)
    WHERE parse_status = 'pending';
CREATE INDEX llm_da_keys_idx ON derived.llm_da (corp_code, bsns_year, reprt_code);

CREATE TRIGGER llm_da_touch_updated_at
    BEFORE UPDATE ON derived.llm_da
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();


-- ═════════════════════════════════════════════════════════════════════════════
--  market — 시장 시세 원천 (공공데이터포털 금융위원회_주식시세정보)
--
--  dart(공시 원천)·derived(파생)와 경계를 지킨다 — 원천이 다르면 스키마도
--  다르다. 밸류에이션(PER·EV/EBITDA)은 여기 종가·시총과 derived 를 조인해
--  만든다 (조인 경로: daily_stock.stock_code = dart.company.stock_code).
-- ═════════════════════════════════════════════════════════════════════════════

CREATE SCHEMA IF NOT EXISTS market;

-- ─────────────────────────────────────────────────────────────────────────────
--  market.daily_stock  ←  getStockPriceInfo (일별 전 종목 시세)
--
--  하루 = 종목당 1행 스냅샷. 상장주식수·시총이 날마다 실리므로 증자·소각이
--  자연 반영된다. 종가는 원본가(수정주가 아님) — 시총·PER 계산에는 이게 맞고,
--  시계열 수익률에는 수정계수가 따로 필요하다 (소스에 없음, 추후 adj_factor).
-- ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE market.daily_stock (
    stock_code      char(6)     NOT NULL,   -- 0패딩 6자리 (krx 조인 함정 주의)
    trade_date      date        NOT NULL,

    itms_nm         text,                   -- 종목명 (소스 원본 — 로그·검수용)
    market          text,                   -- KOSPI / KOSDAQ / KONEX

    open            numeric,                -- 시가 (그날 첫 체결가)
    high            numeric,                -- 고가
    low             numeric,                -- 저가
    close           numeric,                -- 종가 (지표 계산의 기준가)
    volume          bigint,                 -- 거래량 (0 + 종가 존재 = 거래정지 기준가)
    trade_value     numeric,                -- 거래대금
    listed_shares   bigint,                 -- 상장주식수 (그날 스냅샷)
    market_cap      numeric,                -- 시가총액 (소스 제공값 — 직접 곱하지 않는다)

    fetched_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),

    PRIMARY KEY (stock_code, trade_date)
);

COMMENT ON TABLE market.daily_stock IS
    '일별 전 종목 시세 스냅샷 (금융위원회_주식시세정보). 휴장일은 행이 없다';
COMMENT ON COLUMN market.daily_stock.stock_code    IS '종목코드 6자리 0패딩 (dart.company.stock_code 와 조인)';
COMMENT ON COLUMN market.daily_stock.trade_date    IS '거래일 (basDt)';
COMMENT ON COLUMN market.daily_stock.close         IS '종가 — 밸류에이션 지표의 기준가. 수정주가 아님';
COMMENT ON COLUMN market.daily_stock.volume        IS '거래량 — 0인데 종가가 있으면 거래정지(기준가)';
COMMENT ON COLUMN market.daily_stock.listed_shares IS '상장주식수 그날 스냅샷 (증자·소각 자연 반영)';
COMMENT ON COLUMN market.daily_stock.market_cap    IS '시가총액 (소스 제공값 = 종가×상장주식수, 교차검증용)';

CREATE INDEX daily_stock_date_idx ON market.daily_stock (trade_date);

CREATE TRIGGER daily_stock_touch_updated_at
    BEFORE UPDATE ON market.daily_stock
    FOR EACH ROW EXECUTE FUNCTION dart.touch_updated_at();

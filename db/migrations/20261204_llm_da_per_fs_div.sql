-- =============================================================================
--  derived.llm_da 를 (원문, 기준) 단위로 바꾼다 — 2026-12-04
--
--  원문 하나에 연결 주석과 별도 주석이 함께 있는데(표본 91%), 접수번호만 키로
--  쓰면 기준 하나만 담을 수 있어 별도 행이 LLM 값을 받지 못했다.
--  기존 행은 fs_div 가 모두 채워져 있어 그대로 옮겨진다.
--
--    docker exec -i darts-pg psql -U dart -d dartdb < db/migrations/20261204_llm_da_per_fs_div.sql
-- =============================================================================
BEGIN;

ALTER TABLE derived.llm_da DROP CONSTRAINT llm_da_pkey;
ALTER TABLE derived.llm_da ALTER COLUMN fs_div SET NOT NULL;
ALTER TABLE derived.llm_da ADD PRIMARY KEY (rcept_no, fs_div);

ALTER TABLE derived.llm_da DROP CONSTRAINT llm_da_gate_basis_check;
ALTER TABLE derived.llm_da ADD CONSTRAINT llm_da_gate_basis_check
    CHECK (gate_basis IN ('asset_scale','annual_fca','annual_llm','timeseries',
                          'quarter_scale','all_null'));

COMMENT ON TABLE derived.llm_da IS
    '공시 원문 주석의 자산 변동표를 LLM 으로 파싱한 감가상각 4성분. '
    '(원문, 기준) 1건 = 행 1건. gate_passed=true 만 calc_metrics 에 반영';
COMMENT ON COLUMN derived.llm_da.rcept_no   IS '파싱한 원문의 접수번호';
COMMENT ON COLUMN derived.llm_da.fs_div     IS '읽은 주석의 기준 — CFS 연결주석 / OFS 별도주석 (calc_metrics 행과 같은 기준)';
COMMENT ON COLUMN derived.llm_da.unit       IS '금액 단위 — 원문 표 앞 "(단위: X)" 우선, 없으면 LLM 판단. 원 환산은 반영 단계 SQL 이 한다';
COMMENT ON COLUMN derived.llm_da.gate_basis IS '게이트 판정 근거: asset_scale 자산규모 / annual_fca·annual_llm 연간 대비 / timeseries 시계열 기각 / quarter_scale 분기 자산규모 / all_null 값 없음';

COMMIT;

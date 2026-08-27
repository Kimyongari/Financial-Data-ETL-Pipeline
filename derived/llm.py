"""LLM 호출 — OpenAI 호환 chat/completions 엔드포인트.

환경변수 (.env 또는 compose environment):
    LLM_BASE_URL   기본 https://api.openai.com/v1  (GenOS·vLLM·Ollama 등 호환 서버 가능)
    LLM_API_KEY    필수
    LLM_MODEL      필수 (예: gpt-4o-mini)

출력 형식은 프롬프트가 아니라 **response_format(json_schema, strict)** 로 강제한다
— OpenRouter structured outputs. 프롬프트에는 내용 규칙만 남긴다
(당기 표만 · 값은 표 그대로 + 단위 병기 · 애매하면 null).
모델이 structured_outputs 를 지원해야 한다 (qwen/qwen3.8-27b 지원 확인, 2026-08-26).
"""
from __future__ import annotations

import json
import os

import requests

# 규칙의 근거는 tests/da-location-analysis.md 의 3,000건 실측과 실패 사례 분석이다.
# 프롬프트 실측 이력 (실전 연간 50건, 파서 v9 고정 — 산출/게이트 통과):
#   v1  형식 규칙 4개               44 / 37
#   v2  변동표'만' 강제             37 / 34  ← 과잉 보수 (멀쩡한 4건이 null 로)
#   v2.1(현재) 변동표 '우선'으로 완화 43 / 38  ← 채택. 부분값 오류 수정 유지(효성티앤씨 등)
# 바꾸기 전에 같은 50건(md5 'v1v9' 시드)으로 재측정할 것.
PROMPT = """아래는 한국 상장사 공시 원문에서 잘라낸 표들이다. 각 표 앞의
[섹션: 제목 · 단위: X] 헤더가 그 표의 출처와 금액 단위를 알려준다.
이 보고서의 **당기** 감가상각비·상각비를 찾아 JSON 하나로만 답하라.

어떤 표를 읽을 것인가:
1. **자산 변동표를 우선 읽어라** — 기초 → 취득·처분·감가상각 → 기말 구조의 표.
   변동표가 없으면, 자산 종류별 감가상각비가 명확히 구분된 다른 표를 읽어도 된다.
   단 감가상각을 언급만 하는 표(리스, 손상차손 각주 등)는 무시하라.
2. 판매비와관리비·비용 성격별 명세의 "감가상각비 및 상각비" 같은 **합계 항목을
   절대 집지 마라** — 그것은 자산별 상각이 아니다.
3. 연결 기준 표가 있으면 연결을 우선하고 fs_div 에 "CFS"를 적어라. 연결 표가
   없으면 별도 표를 읽고 "OFS", 연결/별도를 구분할 수 없으면 null.

값을 어떻게 적을 것인가:
4. 반드시 당기 표만 읽어라. 전기(비교 표시) 열의 값을 절대 집지 마라.
5. 값은 표에 적힌 숫자 그대로 적어라 (단위 환산 금지). 단, 변동표에서 상각은
   감소라서 괄호나 음수로 표기되곤 한다 — **상각비 값은 양수로** 적어라.
6. 단위는 unit 에 적어라. 섹션 헤더에 단위가 있으면 그것을 우선 신뢰하라.
7. 확신이 없거나 표에 없는 항목은 null. 지어내지 마라 — 빈 값이 틀린 값보다 낫다.

--- 표 ---
"""


# response_format 으로 강제하는 출력 스키마 — 필드 뜻:
# da_ppe 유형자산 감가상각비 / da_intang 무형자산 상각비 /
# da_rou 사용권자산 상각비 / da_invprop 투자부동산 감가상각비
RESPONSE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "da_extraction",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "da_ppe":     {"type": ["number", "null"],
                               "description": "유형자산 감가상각비 (당기, 표 원값)"},
                "da_intang":  {"type": ["number", "null"],
                               "description": "무형자산 상각비 (당기, 표 원값)"},
                "da_rou":     {"type": ["number", "null"],
                               "description": "사용권자산 상각비 (당기, 표 원값)"},
                "da_invprop": {"type": ["number", "null"],
                               "description": "투자부동산 감가상각비 (당기, 표 원값)"},
                "unit":       {"type": ["string", "null"], "enum": ["원", "천원", "백만원", None],
                               "description": "표에 적힌 금액 단위"},
                "fs_div":     {"type": ["string", "null"], "enum": ["CFS", "OFS", None],
                               "description": "읽은 표의 기준 — CFS 연결 / OFS 별도"},
            },
            "required": ["da_ppe", "da_intang", "da_rou", "da_invprop", "unit", "fs_div"],
            "additionalProperties": False,
        },
    },
}


_REASONING_MODES = [{"enabled": False}, {"effort": "low"}, None]
_state = {"mode": 0}   # 프로세스 안에서 성공한 추론 모드를 기억한다


class LlmNotConfigured(RuntimeError):
    """LLM_API_KEY / LLM_MODEL 미설정."""


def settings() -> dict:
    key = os.environ.get("LLM_API_KEY", "").strip()
    model = os.environ.get("LLM_MODEL", "").strip()
    if not key or not model:
        raise LlmNotConfigured(
            "LLM_API_KEY / LLM_MODEL 이 없다 — .env 에 넣고 compose 를 재생성할 것 "
            "(선택: LLM_BASE_URL, 기본 https://api.openai.com/v1)")
    return {"base_url": os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
            "api_key": key, "model": model}


def extract_da(sections: str) -> dict:
    """변동표 텍스트 → 4성분 dict. 실패는 예외로 던진다 (호출자가 failed 기록)."""
    cfg = settings()
    r = requests.post(
        url = f"{cfg['base_url']}/chat/completions",
        headers = {"Authorization": f"Bearer {cfg['api_key']}"},
        json = {
            "model": cfg["model"],
            "temperature": 0,
            "messages": [{"role": "user", "content": PROMPT + sections}],
            "response_format": RESPONSE_SCHEMA,
            # 스키마를 지원하는 제공사로만 라우팅 (OpenRouter provider preference)
            "provider": {"require_parameters": True},
            # 추론 토큰 억제 — 표에서 숫자를 옮겨 적는 작업에 낭비다
            # (qwen: 켜진 채 건당 3분 30초 → 끄면 수초). 단 모델마다 요구가 달라
            # (gemini-3.7-flash 는 reasoning 필수 → enabled:false 가 400) 적응형으로:
            # enabled:false → 거부 시 effort:low → 그것도 거부 시 생략. 성공 모드 기억.
            **( {"reasoning": _REASONING_MODES[_state["mode"]]}
                if _REASONING_MODES[_state["mode"]] is not None else {} ),
        },
        timeout = 120,
    )
    if r.status_code == 400 and "easoning" in r.text and _state["mode"] < len(_REASONING_MODES) - 1:
        _state["mode"] += 1
        return extract_da(sections = sections)
    r.raise_for_status()
    body = r.json()
    text = body["choices"][0]["message"]["content"].strip()
    # strict 스키마라 원칙상 순수 JSON 이지만, 제공사 구현차 대비 최소 방어
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.index("{"):text.rindex("}") + 1]
    out = json.loads(text)
    usage = body.get("usage", {})
    return {
        "da_ppe": out.get("da_ppe"), "da_intang": out.get("da_intang"),
        "da_rou": out.get("da_rou"), "da_invprop": out.get("da_invprop"),
        "unit": out.get("unit"), "fs_div": out.get("fs_div"),
        "model": cfg["model"],
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
    }

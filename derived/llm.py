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

import copy
import json
import os
import time

import requests

# 규칙의 근거는 tests/da-location-analysis.md 의 3,000건 실측과 실패 사례 분석이다.
# 프롬프트 실측 이력 (실전 연간 50건, 파서 v9 고정 — 산출/게이트 통과):
#   v1  형식 규칙 4개               44 / 37
#   v2  변동표'만' 강제             37 / 34  ← 과잉 보수 (멀쩡한 4건이 null 로)
#   v2.1 변동표 '우선'으로 완화 43 / 38  ← 부분값 오류 수정 유지(효성티앤씨 등)
#   v3  (현재) 추출기 v10 에 맞춰 규칙 3(기준별 입력)·6(표 헤더 단위) 수정
# 바꾸기 전에 같은 50건(md5 'v1v9' 시드)으로 재측정할 것.
PROMPT = """아래는 한국 상장사 공시 원문에서 잘라낸 표들이다. 각 표 앞의
[섹션: 제목 · 표 앞 문장: … · 단위: X] 헤더가 그 표의 출처, 무엇에 관한 표인지,
금액 단위를 알려준다.
이 보고서의 **당기** 감가상각비·상각비를 찾아 JSON 하나로만 답하라.

어떤 표를 읽을 것인가:
1. **자산 변동표를 우선 읽어라** — 기초 → 취득·처분·감가상각 → 기말 구조의 표.
   변동표가 없으면, 자산 종류별 감가상각비가 명확히 구분된 다른 표를 읽어도 된다.
   단 감가상각을 언급만 하는 표(리스, 손상차손 각주 등)는 무시하라.
2. 판매비와관리비·비용 성격별 명세의 "감가상각비 및 상각비" 같은 **합계 항목을
   절대 집지 마라** — 그것은 자산별 상각이 아니다.
   같은 상각을 두 표에서 두 번 세지 마라. 예를 들어 현금흐름 조정 표의
   "감가상각비"가 사용권자산을 포함한다고 적혀 있으면 사용권자산을 따로 더하지 마라.
3. 입력된 표는 모두 같은 재무제표 기준(연결 또는 별도)의 주석에서 잘랐다.
   fs_div 에는 표 제목으로 알 수 있으면 "CFS"(연결)·"OFS"(별도), 모르면 null.

값을 어떻게 적을 것인가:
4. 반드시 당기 표만 읽어라. 전기(비교 표시) 열의 값을 절대 집지 마라.
5. 값은 표에 적힌 숫자 그대로 적어라 (단위 환산 금지). 단, 변동표에서 상각은
   감소라서 괄호나 음수로 표기되곤 한다 — **상각비 값은 양수로** 적어라.
6. 단위는 unit 에 적어라. 값을 읽은 표의 헤더에 "단위: X"가 있으면 반드시 그것을 적어라.
7. 확신이 없거나 표에 없는 항목은 null. 지어내지 마라 — 빈 값이 틀린 값보다 낫다.
8. 네 항목은 서로 겹치면 안 된다. 유형자산 변동표 안에 사용권자산이나 투자부동산
   열이 함께 있고 합계 열에 포함돼 있으면, 합계 열 값을 da_ppe 에 적고 그 항목
   (da_rou·da_invprop)은 null 로 둬라. 별도의 리스 표에 같은 사용권자산 상각이
   또 나와도 다시 더하지 마라.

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


# effort:low 를 기본으로 한다 — glm-5.3-flash 실측(2026-08-28):
#   enabled:false 를 받아주는 엔드포인트가 혼잡한 곳뿐이라 건당 60~80초로 라우팅되고,
#   effort:low 는 전 제공사에서 2~4초 + 출력 토큰 1/20. (qwen 시절엔 enabled:false 가
#   최선이었다 — 모델을 되돌리면 이 순서를 재실측할 것)
_REASONING_MODES = [{"effort": "low"}, None]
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


def _claude_schema() -> dict:
    """RESPONSE_SCHEMA 를 Claude structured outputs 가 받는 형태로 바꾼다.

    Claude 는 `type: ["string","null"]` 과 `enum` 을 한 속성에 같이 쓰면 400 이다
    ("Enum value '원' does not match declared type", 2026-12-03 실측) — nullable enum 은
    anyOf 로 풀어야 한다. 필드·허용값은 RESPONSE_SCHEMA 가 계속 단일 출처다.
    """
    schema = copy.deepcopy(RESPONSE_SCHEMA["json_schema"]["schema"])
    for name, prop in schema["properties"].items():
        if isinstance(prop.get("type"), list) and "enum" in prop:
            schema["properties"][name] = {
                "anyOf": [{"type": "string", "enum": [v for v in prop["enum"] if v is not None]},
                          {"type": "null"}],
                "description": prop.get("description", ""),
            }
    return schema


def _extract_da_claude(sections: str, cfg: dict) -> dict:
    """Claude API 네이티브 호출 (POST /v1/messages + output_config.format).

    OpenAI 호환 계층(/v1/chat/completions)을 안 쓰는 이유 (2026-12-03 실측·공식 문서):
      * temperature 0 이 400 ("`temperature` is deprecated for this model")
      * reasoning_effort 가 무시돼 사고량을 못 줄인다 (같은 입력에 출력 토큰 218 vs 53)
      * 문서가 "테스트·비교용, 운영용 아님" 으로 명시
    thinking 은 끈다 (effort:low 와 함께) — 같은 표본 50건 실측 (2026-12-03, claude-haiku-5-5):
        사고 켬(adaptive·low)  건당 5.6초 · 출력 944토큰 · 게이트 통과 13 · unit null 26
        사고 끔(disabled·low)  건당 1.5초 · 출력  57토큰 · 게이트 통과 16 · unit null  5
    표에서 숫자를 옮겨 적는 작업이라 사고 토큰이 비용의 절반을 넘기만 했다.
    추출 구간에 단위 표기가 없으면 Haiku 는 unit 을 null(사고 켬) 또는 "원"(사고 끔)으로
    답했다. 추출기 v10 부터 표마다 원문 단위를 헤더에 붙이고, 최종 단위는 헤더가
    우선한다 (extract.resolve_unit). docs/da-coverage-run.md 참조.
    """
    for attempt in range(6):
        try:
            r = requests.post(
                url = f"{cfg['base_url']}/messages",
                headers = {"x-api-key": cfg["api_key"], "anthropic-version": "2023-06-01",
                           "content-type": "application/json"},
                json = {
                    "model": cfg["model"],
                    "max_tokens": 4096,
                    "thinking": {"type": "disabled"},
                    "messages": [{"role": "user", "content": PROMPT + sections}],
                    "output_config": {"effort": "low",
                                      "format": {"type": "json_schema", "schema": _claude_schema()}},
                },
                timeout = 180,
            )
        except (requests.ConnectionError, requests.Timeout):
            # 2026-12-03 전량 실행에서 SSLEOFError·RemoteDisconnected 209건 — 잠깐 쉬면 붙는다
            if attempt < 5:
                time.sleep(min(2 ** attempt, 60))
                continue
            raise
        # 429(rate limit)·529(과부하)·5xx 는 잠깐 쉬고 재시도 — 키를 다른 서비스와 같이 쓴다
        if r.status_code in (429, 500, 502, 503, 529) and attempt < 5:
            time.sleep(min(float(r.headers.get("retry-after") or 2 ** attempt), 60))
            continue
        break
    if r.status_code >= 400:
        raise RuntimeError(f"Claude API {r.status_code}: {r.text[:300]}")
    body = r.json()
    if body.get("stop_reason") != "end_turn":   # refusal·max_tokens 는 스키마 보장이 없다
        raise RuntimeError(f"Claude stop_reason={body.get('stop_reason')}")
    text = next(b["text"] for b in body["content"] if b["type"] == "text")
    out = json.loads(text)
    usage = body.get("usage", {})
    return {
        "da_ppe": out.get("da_ppe"), "da_intang": out.get("da_intang"),
        "da_rou": out.get("da_rou"), "da_invprop": out.get("da_invprop"),
        "unit": out.get("unit"), "fs_div": out.get("fs_div"),
        "model": cfg["model"],
        "prompt_tokens": usage.get("input_tokens", 0),
        "completion_tokens": usage.get("output_tokens", 0),
    }


def extract_da(sections: str) -> dict:
    """변동표 텍스트 → 4성분 dict. 실패는 예외로 던진다 (호출자가 failed 기록)."""
    cfg = settings()
    if "api.anthropic.com" in cfg["base_url"]:
        return _extract_da_claude(sections = sections, cfg = cfg)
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
            # GenOS/vLLM 서빙용 thinking 끄기 — qwen3 는 기본 ON 이라 이게 없으면
            # 건당 수십 초 + finish_reason=length 로 잘린다 (2026-08-28 실측 1186).
            # OpenRouter 등 다른 게이트웨이는 이 필드를 무시한다.
            "chat_template_kwargs": {"enable_thinking": False},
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

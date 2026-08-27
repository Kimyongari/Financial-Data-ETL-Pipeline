"""설정 해석 — Variable → 환경변수 → 기본값 순.

Airflow 안에서는 Variable 을 우선한다. UI·CLI 로 즉시 바꿀 수 있어서 운영 중
튜닝에 적합하다. `.env` 는 컨테이너 생성 시점에만 읽히므로 바꾸려면 재생성이
필요한데, Variable 은 다음 태스크 실행에 바로 반영된다.

    docker compose exec airflow-scheduler \\
        airflow variables set dart_request_interval_sec 0.5

Airflow 밖(`uv run`)에서는 `airflow.sdk` import 가 실패하므로 환경변수로 떨어진다.
그래서 `dart` 패키지는 Airflow 없이도 그대로 돌아간다.

주의 1 · `Variable.get(key, default=...)` 로 부르면 Variable 이 없어도 예외를 던지지
        않고 default 를 리턴한다. 그러면 **환경변수 폴백에 영구히 도달하지 못한다.**
        그래서 여기서는 default 를 넘기지 않고, 예외를 받아 폴백한다.

주의 2 · Airflow 3 의 `airflow.sdk.Variable` 은 **태스크 실행 컨텍스트에서만**
        동작한다. DAG 파싱 중이나 CLI(`python -c`)에서는 예외가 나므로 자동으로
        환경변수로 떨어진다. 실측(2026-08-21):

            태스크 안   Variable=0.55, env 없음  → 0.55  (Variable 우선)
            태스크 밖   Variable=0.55, env=0.88  → 0.88  (env 폴백)

        의도한 동작과 일치한다. 태스크에서는 UI 로 즉시 튜닝하고,
        Airflow 밖 스크립트에서는 `.env` 를 쓴다.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)


def _setting(name: str, default):
    """Variable → 환경변수 → default 순으로 찾는다.

    환경변수 이름은 Variable 이름의 대문자다.
        dart_request_interval_sec  →  DART_REQUEST_INTERVAL_SEC

    `except Exception` 이 넓은 건 의도적이다. 세 경우를 모두 폴백으로 처리한다.
        * Airflow 미설치 (ImportError) — 로컬 uv 실행
        * Variable 미등록 (AirflowRuntimeError)
        * 메타DB 접근 불가
    """
    try:
        from airflow.sdk import Variable
        return Variable.get(key = name)        # default 를 주지 않는다 (위 주의 참고)
    except Exception:
        return os.environ.get(name.upper(), default)


def api_keys() -> list[str]:
    """OpenDART 인증키 목록.

    Variable `dart_api_keys` 는 JSON 배열이고 compose 가
    `AIRFLOW_VAR_DART_API_KEYS` 로 주입한다.
    환경변수 경로는 `DART_API_KEY_1..N` 을 모아 쓴다.
    """
    try:
        from airflow.sdk import Variable
        keys = [k for k in Variable.get(key = "dart_api_keys", deserialize_json = True) if k]
        if keys:
            return keys
    except Exception:  # Airflow 미설치 또는 Variable 미등록
        pass
    return [v for k, v in sorted(os.environ.items())
            if k.startswith("DART_API_KEY_") and v and v.strip()]


def request_interval() -> float:
    """같은 프로세스에서 연속 요청 사이의 최소 간격(초).

    키 한도와 별개로 호출 IP 는 하나다. 배치가 동시에 N개 돌면
    전체 초당 요청은 (1 / interval) × N 이 된다.
    """
    return float(_setting("dart_request_interval_sec", 0.3))


def chunk_size() -> int:
    """동적 태스크 매핑 배치당 회사 수.

    너무 크면 재시도 단위가 커지고, 너무 작으면 태스크 오버헤드가 커진다.
    매핑 개수 상한(`core.max_map_length`, 기본 1024)도 함께 고려해야 한다.
    """
    return int(_setting("dart_company_chunk_size", 100))


def report_chunk_size() -> int:
    """보고서 DAG 의 배치당 회사 수.

    회사 배치보다 훨씬 작게 잡는다 — 회사당 원문이 수십 건이고 건당
    다운로드가 수 MB 라, 배치 하나가 곧 수백 콜·수백 MB 다.
    """
    return int(_setting("dart_report_chunk_size", 10))


def describe() -> dict:
    """현재 해석된 설정값. 로그·디버깅용 (인증키는 마스킹)."""
    ks = api_keys()
    return {
        "api_keys": f"{len(ks)}개" + (f" ({ks[0][:4]}…{ks[0][-4:]})" if ks else ""),
        "request_interval_sec": request_interval(),
        "chunk_size": chunk_size(),
    }

def stmt_begin_year() -> int:
    """재무제표 추출 시작년도.

    2020일 경우 2020년도부터 현재년도(2026)까지
    연결, 별도 1분기, 반기, 3분기, 사업 보고서의 재무제표를 추출한다.

    주의: 기본값이 0 이면 range(0, 현재년도) 가 2천 년치 × 8콜 루프가 된다.
    반드시 실제 시작 연도를 기본값으로 둔다.
    """
    return int(_setting("dart_stmt_begin_year", 2020))
"""OpenDART API 클라이언트 — 인증키 로테이션 포함.

OpenDART 는 키당 일 20,000콜 제한이 있다. 키 여러 개를 돌려 쓰되,
응답 status 에 따라 대응이 완전히 달라야 한다. 특히 `013`(조회된 데이터 없음)은
**정상 응답**이라 재시도하면 안 된다 — 이걸 오류로 처리하면 비상장·해외법인에서
무한 재시도가 돈다.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

import requests

log = logging.getLogger(__name__)

BASE = "https://opendart.fss.or.kr/api"

# 정상으로 취급하는 status (호출자가 내용을 보고 판단한다)
OK = "000"
NO_DATA = "013"

# document.xml 전용 — 원문 파일이 서버에 없음. 재시도 무의미.
NO_FILE = "014"

# 키를 소진 처리하고 다음 키로 넘어가야 하는 status
QUOTA = {"020"}

# 키 자체가 못 쓰는 것 — 재시도 무의미, 영구 제외
DEAD_KEY = {"010", "011", "012", "901"}

# 잠시 뒤 재시도할 status
TRANSIENT = {"800"}

MESSAGES = {
    "000": "정상",
    "010": "등록되지 않은 키",
    "011": "사용할 수 없는 키",
    "012": "접근할 수 없는 IP",
    "013": "조회된 데이터 없음",
    "014": "파일이 존재하지 않음",
    "020": "요청 제한 초과",
    "021": "조회 가능한 회사 개수 초과",
    "100": "부적절한 필드 값",
    "101": "부적절한 접근",
    "800": "시스템 점검 중",
    "900": "정의되지 않은 오류",
    "901": "개인정보보유기간 만료",
}


class DartError(RuntimeError):
    """재시도해도 소용없는 오류 (파라미터 버그 등)."""


class DocumentNotAvailable(DartError):
    """원문 파일이 서버에 없음 (status 014). 실측으로 실제 존재하는 케이스다 —
    오류가 아니라 '원문 없는 공시'로 기록해야 한다."""


class AllKeysExhausted(RuntimeError):
    """쓸 수 있는 키가 남지 않음. 다음 날 한도 초기화까지 진행 불가."""


@dataclass
class _Key:
    value: str
    exhausted: bool = False   # 오늘 한도 소진 (status 020)
    dead: bool = False        # 영구 사용 불가 (010/011/012/901)
    calls: int = 0

    @property
    def usable(self) -> bool:
        return not (self.exhausted or self.dead)

    @property
    def masked(self) -> str:
        return f"{self.value[:4]}…{self.value[-4:]}"


@dataclass
class DartClient:
    """스레드 안전한 OpenDART 클라이언트.

    Parameters
    ----------
    keys
        인증키 목록. 빈 문자열은 자동으로 걸러진다.
    min_interval
        같은 프로세스 안에서 연속 요청 사이의 최소 간격(초).
        키 한도와 별개로 호출 IP 는 하나이므로 보수적으로 잡는다.
    timeout
        HTTP 타임아웃(초).
    max_transient_retries
        status 800 / 네트워크 오류 재시도 횟수.
    """

    keys: list[str]
    min_interval: float = 0.3
    timeout: float = 20.0
    max_transient_retries: int = 3

    _keys: list[_Key] = field(init=False, repr=False)
    _idx: int = field(default=0, init=False, repr=False)
    _last_call: float = field(default=0.0, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _session: requests.Session = field(default_factory=requests.Session, init=False, repr=False)

    def __post_init__(self) -> None:
        self._keys = [_Key(value = k.strip()) for k in self.keys if k and k.strip()]
        if not self._keys:
            raise ValueError("사용할 수 있는 OpenDART 인증키가 없다")
        log.info("DartClient 준비 — 키 %d개", len(self._keys))

    # ── 내부 ────────────────────────────────────────────────────────────────
    def _acquire_key(self) -> _Key:
        """라운드로빈으로 쓸 수 있는 키를 하나 고른다."""
        with self._lock:
            for _ in range(len(self._keys)):
                k = self._keys[self._idx % len(self._keys)]
                self._idx += 1
                if k.usable:
                    return k
            raise AllKeysExhausted(
                "모든 키가 소진되거나 사용 불가 상태다: "
                + ", ".join(
                    f"{k.masked}({'소진' if k.exhausted else '불가'})" for k in self._keys
                )
            )

    def _throttle(self) -> None:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()

    # ── 공개 API ────────────────────────────────────────────────────────────
    def call_json(self, path: str, **params) -> dict:
        """JSON 엔드포인트 호출. status 000 또는 013 인 dict 를 돌려준다.

        013 은 정상 응답이므로 예외로 만들지 않는다. 호출자가
        `resp["status"] == NO_DATA` 로 판단한다.
        """
        transient = 0
        while True:
            key = self._acquire_key()
            self._throttle()
            try:
                r = self._session.get(
                    url = f"{BASE}/{path}",
                    params = {"crtfc_key": key.value, **params},
                    timeout = self.timeout,
                )
                r.raise_for_status()
                data = r.json()
            except (requests.RequestException, ValueError) as e:
                transient += 1
                if transient > self.max_transient_retries:
                    raise DartError(f"{path} 요청 실패 ({params}): {e}") from e
                sleep = 2**transient
                log.warning("%s 네트워크 오류 %s — %ds 후 재시도", path, e, sleep)
                time.sleep(sleep)
                continue

            key.calls += 1
            status = str(data.get("status", "?"))

            if status in (OK, NO_DATA):
                return data

            if status in QUOTA:
                key.exhausted = True
                log.warning("키 %s 한도 소진 — 다음 키로 전환", key.masked)
                continue

            if status in DEAD_KEY:
                key.dead = True
                log.error("키 %s 사용 불가 (%s: %s) — 영구 제외",
                          key.masked, status, MESSAGES.get(status, "?"))
                continue

            if status in TRANSIENT:
                transient += 1
                if transient > self.max_transient_retries:
                    raise DartError(f"{path}: {status} {MESSAGES.get(status)} (재시도 초과)")
                sleep = 5 * transient
                log.warning("OpenDART 점검 중(%s) — %ds 후 재시도", status, sleep)
                time.sleep(sleep)
                continue

            # 100/101/900 등 — 요청 자체가 잘못됐다. 재시도 금지.
            raise DartError(
                f"{path} 응답 {status} ({MESSAGES.get(status, '?')}): "
                f"{data.get('message')} params={params}"
            )

    def call_bytes(self, path: str, **params) -> bytes:
        """ZIP 등 바이너리를 돌려주는 엔드포인트(corpCode.xml) 호출.

        오류일 때는 바이너리가 아니라 XML/JSON 으로 status 를 돌려주므로
        내용을 보고 구분한다.
        """
        transient = 0
        while True:
            key = self._acquire_key()
            self._throttle()
            try:
                r = self._session.get(
                    url = f"{BASE}/{path}",
                    params = {"crtfc_key": key.value, **params},
                    timeout = max(self.timeout, 60.0),
                )
                r.raise_for_status()
                body = r.content
            except requests.RequestException as e:
                transient += 1
                if transient > self.max_transient_retries:
                    raise DartError(f"{path} 요청 실패: {e}") from e
                time.sleep(2**transient)
                continue

            key.calls += 1

            # ZIP 은 'PK' 로 시작한다. 아니면 오류 응답이다.
            if body[:2] == b"PK":
                return body

            status = _extract_status(body = body)
            if status == NO_FILE:
                raise DocumentNotAvailable(f"{path}: 원문 파일 없음 (status 014, {params})")
            if status in QUOTA:
                key.exhausted = True
                log.warning("키 %s 한도 소진 — 다음 키로 전환", key.masked)
                continue
            if status in DEAD_KEY:
                key.dead = True
                log.error("키 %s 사용 불가 (%s) — 영구 제외", key.masked, status)
                continue
            if status in TRANSIENT:
                transient += 1
                if transient > self.max_transient_retries:
                    raise DartError(f"{path}: {status} 재시도 초과")
                time.sleep(5 * transient)
                continue
            raise DartError(
                f"{path} 이 ZIP 이 아닌 응답을 돌려줬다 "
                f"(status={status} {MESSAGES.get(status or '', '?')}): {body[:200]!r}"
            )

    def stats(self) -> dict:
        return {
            "keys": len(self._keys),
            "usable": sum(k.usable for k in self._keys),
            "exhausted": sum(k.exhausted for k in self._keys),
            "dead": sum(k.dead for k in self._keys),
            "calls": sum(k.calls for k in self._keys),
            "per_key": {k.masked: k.calls for k in self._keys},
        }

def make_client(*, min_interval: float | None = None) -> DartClient:
    """태스크·스크립트 안에서 호출한다. 모듈 최상위에서 부르지 말 것."""
    from . import config
    return DartClient(
        keys = config.api_keys(),
        min_interval = config.request_interval() if min_interval is None else min_interval,
    )

def _extract_status(body: bytes) -> str | None:
    """오류 응답(XML 또는 JSON)에서 status 코드를 뽑아낸다."""
    text = body[:600].decode(encoding = "utf-8", errors = "replace")
    for marker, end in (("<status>", "</status>"), ('"status":"', '"')):
        if marker in text:
            start = text.index(marker) + len(marker)
            tail = text[start:]
            return tail[: tail.index(end)] if end in tail else None
    return None

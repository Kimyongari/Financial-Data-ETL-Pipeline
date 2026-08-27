"""DartClient 의 status 분기와 키 로테이션 테스트.

네트워크를 타지 않는다 — requests.Session.get 을 가짜로 바꿔 응답을 주입한다.
검증하려는 것은 "어떤 status 에 어떻게 반응하는가" 이고, 그게 이 클라이언트의
전부다. 특히 `013`(조회된 데이터 없음)을 오류로 처리하지 않는 것이 중요하다 —
그걸 재시도하면 비상장·해외법인에서 무한 루프가 돈다.
"""
from __future__ import annotations

import pytest
from dart.client import AllKeysExhausted, DartClient, DartError

KEYS = ["k1" + "0" * 38, "k2" + "0" * 38, "k3" + "0" * 38]


class FakeResponse:
    def __init__(self, payload = None, content = b""):
        self._payload = payload
        self.content = content

    def raise_for_status(self):
        pass

    def json(self):
        if self._payload is None:
            raise ValueError("JSON 아님")
        return self._payload


def client(monkeypatch, responses):
    """responses 를 순서대로 돌려주는 클라이언트를 만든다."""
    c = DartClient(keys = list(KEYS), min_interval = 0.0)
    seq = iter(responses)
    used_keys = []

    def fake_get(url, params=None, timeout=None):
        used_keys.append(params["crtfc_key"])
        return next(seq)

    monkeypatch.setattr(target = c._session, name = "get", value = fake_get)
    return c, used_keys


class TestStatusHandling:
    def test_000_은_그대로_반환(self, monkeypatch):
        c, _ = client(monkeypatch = monkeypatch, responses = [FakeResponse(payload = {"status": "000", "corp_name": "삼성전자"})])
        assert c.call_json(path = "company.json", corp_code = "00126380")["corp_name"] == "삼성전자"

    def test_013_은_예외가_아니다(self, monkeypatch):
        """조회된 데이터 없음은 정상 응답이다. 호출자가 판단해야 한다."""
        c, used = client(monkeypatch = monkeypatch, responses = [FakeResponse(payload = {"status": "013", "message": "없음"})])
        resp = c.call_json(path = "company.json", corp_code = "00000000")
        assert resp["status"] == "013"
        assert len(used) == 1, "013 에 재시도하면 안 된다"

    def test_100_은_재시도하지_않고_예외(self, monkeypatch):
        c, used = client(monkeypatch = monkeypatch, responses = [FakeResponse(payload = {"status": "100", "message": "부적절"})])
        with pytest.raises(DartError, match="100"):
            c.call_json(path = "company.json", corp_code = "x")
        assert len(used) == 1, "파라미터 오류에 재시도하면 안 된다"


class TestKeyRotation:
    def test_020_이면_다음_키로_전환(self, monkeypatch):
        c, used = client(monkeypatch = monkeypatch, responses = [
            FakeResponse(payload = {"status": "020"}),          # 1번 키 소진
            FakeResponse(payload = {"status": "000", "ok": 1}),  # 2번 키로 성공
        ])
        assert c.call_json(path = "company.json")["ok"] == 1
        assert used[0] != used[1], "키가 바뀌어야 한다"
        assert c.stats()["exhausted"] == 1

    def test_소진된_키는_다시_쓰지_않는다(self, monkeypatch):
        c, used = client(monkeypatch = monkeypatch, responses = [
            FakeResponse(payload = {"status": "020"}),
            FakeResponse(payload = {"status": "000"}),
            FakeResponse(payload = {"status": "000"}),
        ])
        c.call_json(path = "company.json")
        c.call_json(path = "company.json")
        assert used[0] not in used[1:], "소진된 키가 재사용됐다"

    def test_010_은_키를_영구_제외(self, monkeypatch):
        c, _ = client(monkeypatch = monkeypatch, responses = [
            FakeResponse(payload = {"status": "010"}),
            FakeResponse(payload = {"status": "000"}),
        ])
        c.call_json(path = "company.json")
        s = c.stats()
        assert s["dead"] == 1
        assert s["usable"] == len(KEYS) - 1

    def test_모든_키_소진되면_AllKeysExhausted(self, monkeypatch):
        c, _ = client(monkeypatch = monkeypatch, responses = [FakeResponse(payload = {"status": "020"})] * len(KEYS))
        with pytest.raises(AllKeysExhausted):
            c.call_json(path = "company.json")

    def test_라운드로빈으로_고르게_쓴다(self, monkeypatch):
        c, used = client(monkeypatch = monkeypatch, responses = [FakeResponse(payload = {"status": "000"})] * 6)
        for _ in range(6):
            c.call_json(path = "company.json")
        assert len(set(used)) == len(KEYS)
        assert all(v == 2 for v in c.stats()["per_key"].values())


class TestCallBytes:
    def test_ZIP_은_그대로_반환(self, monkeypatch):
        zip_bytes = b"PK\x03\x04" + b"\x00" * 20
        c, _ = client(monkeypatch = monkeypatch, responses = [FakeResponse(content = zip_bytes)])
        assert c.call_bytes(path = "corpCode.xml") == zip_bytes

    def test_XML_오류응답은_status_를_읽어_처리(self, monkeypatch):
        """corpCode.xml 은 오류일 때 ZIP 이 아니라 XML 로 status 를 준다."""
        c, used = client(monkeypatch = monkeypatch, responses = [
            FakeResponse(content = b"<result><status>020</status></result>"),
            FakeResponse(content = b"PK\x03\x04ok"),
        ])
        assert c.call_bytes(path = "corpCode.xml") == b"PK\x03\x04ok"
        assert used[0] != used[1]

    def test_JSON_오류응답도_처리(self, monkeypatch):
        c, _ = client(monkeypatch = monkeypatch, responses = [FakeResponse(content = b'{"status":"010","message":"x"}'),
                                    FakeResponse(content = b"PK\x03\x04ok")])
        assert c.call_bytes(path = "corpCode.xml") == b"PK\x03\x04ok"


class TestConstruction:
    def test_빈_키는_걸러진다(self):
        c = DartClient(keys = ["", "  ", KEYS[0]])
        assert c.stats()["keys"] == 1

    def test_키가_하나도_없으면_에러(self):
        with pytest.raises(ValueError, match="인증키"):
            DartClient(keys = ["", None])

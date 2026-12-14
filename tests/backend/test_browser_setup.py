"""가상 확장 Origin과 임시 DB로 일회성 연결·승인 결과의 소유권을 검증한다."""

import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from backend import browser_setup
from backend.activity_store import ActivityStore
from backend.app import create_app

DESKTOP = {"X-ContextTrace-Client": "desktop"}
ORIGIN = "chrome-extension://" + "b" * 32
EXTENSION = {"Origin": ORIGIN}
OPTIONS = {"collect_urls": False, "collect_body": True, "extension_id": "b" * 32}
TOKEN = "test-only-existing-browser-token"
BASE = "/browser/setup"


@pytest.fixture
def client(tmp_path):
    """실제 HTTP·검증 경로와 테스트 전용 토큰을 사용한다."""
    with TestClient(create_app(activity_store=ActivityStore(tmp_path / "activity.db"),
                               browser_token=TOKEN, collection_interval=None)) as api:
        yield api


def start(client):
    """데스크톱이 한 번 사용할 새 코드를 발급한다."""
    response = client.post(BASE + "/start", headers=DESKTOP, json=OPTIONS)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    code = response.json()["data"]["code"]
    assert re.fullmatch(r"[a-zA-Z0-9_-]{43}", code)
    return code


def status(client):
    """데스크톱 상태 API의 응답에 비밀 정보가 포함되지 않음을 함께 확인한다."""
    response = client.get(BASE + "/status", headers=DESKTOP)
    assert response.status_code == 200 and set(response.json()["data"]) == {"state"}
    return response.json()["data"]["state"]


@pytest.mark.parametrize("browser", ["chrome", "edge"])
def test_manager_guide_is_independent_of_pairing(client, browser):
    """설치 전에도 선택한 브라우저의 주소만 보여 주고 다른 탭의 연결 시도는 유지한다."""
    url = f"{BASE}?extension={OPTIONS['extension_id']}&manager={browser}"
    first = client.get(url)
    assert first.status_code == 200 and status(client) == "idle"
    code = start(client)
    guide = client.get(url)
    assert guide.status_code == 200 and "refresh" not in guide.text
    assert TOKEN not in guide.text and code not in guide.text and OPTIONS["extension_id"] not in guide.text
    assert f'value="{browser}://extensions/"' in guide.text
    assert "Ctrl+L" in guide.text and "Ctrl+V" in guide.text and "Enter" in guide.text
    assert 'id="copy"' in guide.text and "Ctrl+C" in guide.text and "확장 폴더 경로 복사" in guide.text
    assert guide.headers["Cache-Control"] == "no-store" and guide.headers["Referrer-Policy"] == "no-referrer"
    policy = guide.headers["Content-Security-Policy"]
    assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
    nonce = re.search(r'<script nonce="([a-zA-Z0-9_-]+)">', guide.text)[1]
    assert f"script-src 'nonce-{nonce}'" in policy and nonce not in first.text
    assert status(client) == "waiting" and "refresh" in client.get(BASE).text
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": code}).status_code == 200
    assert client.get(url).status_code == 200 and status(client) == "claimed"


@pytest.mark.parametrize("query", [
    "manager=chrome", "extension=bad&manager=edge", "extension={id}&manager=safari",
    "extension={id}&manager=chrome&manager=edge", "extension={id}&manager=chrome&extra=yes",
    "extension={id}&manager=chrome%22%3E%3Cscript%3E", "manager=chrome&extension={id}",
])
def test_manager_guide_only_recognizes_the_desktop_query(client, query):
    """비정상 쿼리는 스크립트가 없는 기존 연결 안내로 처리한다."""
    response = client.get(BASE + "?" + query.format(id=OPTIONS["extension_id"]))
    assert "<script" not in response.text and "://extensions/" not in response.text
    assert status(client) == "idle"


@pytest.mark.parametrize("granted,expected", [(True, "complete"), (False, "denied")])
def test_setup_binds_grant_to_one_extension_and_preserves_legacy_connection(client, granted, expected):
    """본문 선택 시 URL도 요청하고, 같은 확장의 동일한 완료 재전송만 허용한다."""
    assert status(client) == "idle"
    code = start(client)
    assert status(client) == "waiting"
    landing = client.get(BASE)
    assert landing.headers["Referrer-Policy"] == "no-referrer" and landing.headers["Cache-Control"] == "no-store"
    assert "refresh" in landing.text and "<script" not in landing.text and TOKEN not in landing.text
    assert code not in landing.text and "확장 관리" in landing.text
    other = {"Origin": "chrome-extension://" + "c" * 32}
    assert client.post(BASE + "/claim", headers=other, json={"code": code}).status_code == 403
    assert status(client) == "waiting"
    claim = client.post(BASE + "/claim", headers=EXTENSION, json={"code": code})
    assert claim.status_code == 200 and claim.headers["Access-Control-Allow-Origin"] == ORIGIN
    assert claim.headers["Cache-Control"] == "no-store"
    data = claim.json()["data"]
    receipt = data.pop("receipt")
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", receipt) and receipt != code
    assert data == {"token": TOKEN, "collect_urls": True, "collect_body": True}
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": code}).status_code == 403
    assert client.post("/browser/connection", headers={"Authorization": "Bearer " + TOKEN}).status_code == 200
    assert status(client) == "claimed"
    payload = {"receipt": receipt, "granted": granted}
    proof = {"receipt": receipt}
    assert client.post(BASE + "/check", headers=other, json=proof).status_code == 403
    assert client.post(BASE + "/check", headers=EXTENSION, json={"receipt": code}).status_code == 403
    assert client.post(BASE + "/check", headers=EXTENSION, json=payload).status_code == 422
    for _ in range(2):
        check = client.post(BASE + "/check", headers=EXTENSION, json=proof)
        assert check.json() == {"ok": True, "data": {"state": "claimed"}, "error": None}
    assert client.post(BASE + "/complete", headers=other, json=payload).status_code == 403
    assert client.post(BASE + "/complete", headers=EXTENSION, json={**payload, "receipt": code}).status_code == 403
    for _ in range(2):
        assert client.post(BASE + "/complete", headers=EXTENSION, json=payload).json()["data"] == {"state": expected}
    assert client.post(BASE + "/complete", headers=EXTENSION, json={**payload, "granted": not granted}).status_code == 403
    assert status(client) == expected and "refresh" not in client.get(BASE).text
    assert client.post(BASE + "/check", headers=EXTENSION, json=proof).status_code == 403


def test_new_and_expired_grants_cannot_be_used(client, monkeypatch):
    """다른 마법사 시작·서버 기준 만료 후에는 이전 코드와 영수증으로 권한을 얻지 못한다."""
    tick = [1000]
    monkeypatch.setattr(browser_setup, "monotonic", lambda: tick[0])
    old, new = start(client), start(client)
    assert old != new
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": old}).status_code == 403
    tick[0] += browser_setup.SETUP_LIFETIME
    assert status(client) == "idle"
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": new}).status_code == 403
    for restart in (True, False):
        result = client.post(BASE + "/claim", headers=EXTENSION, json={"code": start(client)}).json()["data"]
        if restart:
            start(client)
        else:
            tick[0] += browser_setup.SETUP_LIFETIME - 1
            assert client.post(BASE + "/check", headers=EXTENSION, json={"receipt": result["receipt"]}).status_code == 200
            tick[0] += 1
        assert client.post(BASE + "/check", headers=EXTENSION, json={"receipt": result["receipt"]}).status_code == 403
        assert client.post(BASE + "/complete", headers=EXTENSION, json={
            "receipt": result["receipt"], "granted": True,
        }).status_code == 403


@pytest.mark.parametrize("origin", [None, "null", "https://example.test", "chrome-extension://" + "z" * 32,
                                    ORIGIN + ".example.test", ORIGIN + "/"])
def test_public_or_missing_origins_get_no_grant(client, origin):
    """로컬 안내 페이지·일반 사이트·형식이 틀린 확장에는 실제 코드가 있어도 키를 공개하지 않는다."""
    headers = {} if origin is None else {"Origin": origin}
    code = start(client)
    denied = client.post(BASE + "/claim", headers=headers, json={"code": code})
    assert denied.status_code == 403 and TOKEN not in denied.text and code not in denied.text
    assert "access-control-allow-origin" not in denied.headers and status(client) == "waiting"
    # 사용자 입력을 흉내 내는 일반 페이지는 마법사의 시작이나 상태 조회도 할 수 없다.
    assert client.post(BASE + "/start", headers=headers, json=OPTIONS).status_code == 403
    assert client.get(BASE + "/status", headers=headers).status_code == 403


def test_setup_allows_one_claim_when_two_tabs_submit_the_same_code(client):
    """두 탭이 동시에 권한을 받으려 해도 한 응답에만 토큰을 싣는다."""
    code = start(client)
    def claim(_):
        return client.post(BASE + "/claim", headers=EXTENSION, json={"code": code}).status_code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(claim, range(2))) == [200, 403]


def test_setup_rejects_coercion_extra_fields_and_browser_desktop_headers(client):
    """브라우저가 데스크톱 헤더를 흉내 내거나 참/거짓 문자열을 보내도 허용하지 않는다."""
    for invalid in ({**OPTIONS, "collect_body": "true"}, {**OPTIONS, "unexpected": 1},
                    {**OPTIONS, "extension_id": "z" * 32}, {"collect_urls": True, "collect_body": False}):
        assert client.post(BASE + "/start", headers=DESKTOP, json=invalid).status_code == 422
    for origin in (EXTENSION, {"Origin": "https://example.test"}):
        assert client.get(BASE + "/status", headers={**DESKTOP, **origin}).status_code == 403
        assert client.post(BASE + "/start", headers={**DESKTOP, **origin}, json=OPTIONS).status_code == 403
    code = start(client)
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": "x" * 43}).status_code == 403
    assert client.post(BASE + "/claim", headers=EXTENSION, json={"code": code, "other": True}).status_code == 422
    assert client.post(BASE + "/claim", headers=EXTENSION, json={}).status_code == 422
    assert status(client) == "waiting"

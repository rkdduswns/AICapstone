"""실제 DB의 작업 ID·출처·본문 연결과 잘못된 연결 거부를 검증한다."""

import sqlite3
from datetime import datetime, timedelta, timezone
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from backend.privacy import PrivacyPolicy
from client.document_content_client import read_record_document_content
from client.records_client import read_recent_records
from client.search_client import read_search_results
from client.web_content_client import read_record_web_content
from shared.browser import UrlBlockRule
from shared.search import SearchRequest

AUTH = {"Authorization": "Bearer example-test-token"}
DESKTOP = {"X-ContextTrace-Client": "desktop"}


@pytest.fixture
def runtime(tmp_path):
    """OS 응답만 가상화하고 실제 추적기·HTTP 처리·DB를 사용한다."""
    state = SimpleNamespace(tick=0, process="chrome.exe", title="가상 페이지")
    detector = SimpleNamespace(
        get_active_window_handle=lambda: getattr(state, "handle", 1), get_process_id=lambda handle: 123,
        get_process_name=lambda pid: state.process, normalize_app_name=lambda name: name,
        get_window_title=lambda handle: state.title,
    )
    store = ActivityStore(tmp_path / "activity.db")
    tracker = ActivityTracker(detector=detector, store=store, clock=lambda: state.tick,
        now=lambda: datetime(2026, 10, 22, tzinfo=timezone.utc) + timedelta(seconds=state.tick))
    app = create_app(activity_tracker=tracker, activity_store=store, collection_interval=None,
                     browser_token="example-test-token", clipboard_reader=lambda: None)
    client = TestClient(app)
    # 첫 관측부터 같은 창을 2초 유지한 상태에서 출처 연결을 시작한다.
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick = 2
    return client, state, store, tracker


def source(client, record_id, url="https://example.test/a", browser="chrome", *, visit_id=None):
    """작업 ID를 명시한 브라우저 출처를 실제 API에 전송한다."""
    data = {"browser": browser, "url": url, "page_title": "가상 페이지", "record_id": record_id}
    if visit_id:
        data["visit_id"] = visit_id
    return client.post("/browser/source", headers=AUTH, json=data)


def begin_visit(client):
    """탭에 돌아온 순간에는 브라우저 종류만 전송한다."""
    response = client.post("/browser/visit", headers=AUTH, json={"browser": "chrome"})
    assert response.status_code == 200
    return response.json()["data"]["visit_id"]


@pytest.mark.parametrize(("browser", "process"), [("chrome", "chrome.exe"), ("edge", "msedge.exe")])
@pytest.mark.parametrize("rule", [
    {"kind": "domain", "value": "example.test"},
    {"kind": "exact", "value": "https://sub.example.test/private"},
    {"kind": "prefix", "value": "https://sub.example.test/pri"},
])
def test_url_rules_hide_unconfirmed_titles_and_skip_browser_copies(runtime, browser, process, rule):
    """차단 응답 전후에 폴링과 복사가 일어나도 제목·본문·클립보드가 저장되지 않는다."""
    client, state, store, _ = runtime
    state.process, state.title, state.seq = process, "미공개회의자료", 1
    collector = client.app.state.clipboard_collector
    collector._stamp = lambda: (state.seq, 123)
    collector._clipboard_reader = lambda: pytest.fail("브라우저 복사 내용 읽음")
    status = client.put("/privacy/blocked-urls", headers=DESKTOP, json={"blocked_urls": [rule]})
    assert status.json()["data"]["recording"]["reason"] == "blocked_url"
    assert client.put("/privacy/clipboard", headers=DESKTOP, json={"clipboard_enabled": True}).status_code == 200
    visit = client.post("/browser/visit", headers=AUTH, json={"browser": browser}).json()["data"]["visit_id"]
    state.tick += 2.1
    state.seq += 1
    response = client.get("/activity/current")
    assert state.title not in response.text
    current = response.json()["data"]
    assert current["record_id"] is None and not store.get_recent_records()
    page = {"browser": browser, "page_title": state.title, "pending_browser_id": current["pending_browser_id"],
            "visit_id": visit, "url": "https://sub.example.test/private?ref=1"}
    assert client.post("/browser/source", headers=AUTH, json=page).status_code == 403
    state.tick += 3
    state.seq += 1
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    reopened = ActivityStore(store._db_path)
    assert not reopened.get_recent_records()
    assert not reopened.get_recent_browser_source_records()
    assert not reopened.get_recent_clipboard_records()
    assert not client.get("/records/search", params={"keyword": state.title}).json()["data"]["records"]

    # 같은 제목의 허용 탭으로 전환하면 이전 표식은 폐기하고 새 방문의 체류 시간을 확인한다.
    visit = client.post("/browser/visit", headers=AUTH, json={"browser": browser}).json()["data"]["visit_id"]
    page.update(url="https://public.test/allowed", page_title="공개 자료", visit_id=visit)
    assert client.post("/browser/source", headers=AUTH, json=page).status_code == 409
    page["pending_browser_id"] = client.get("/activity/current").json()["data"]["pending_browser_id"]
    assert client.post("/browser/source", headers=AUTH, json=page).status_code == 409
    state.tick += 2.1
    assert client.post("/browser/source", headers=AUTH, json={**page, "record_id": 1}).status_code == 422
    saved = client.post("/browser/source", headers=AUTH, json=page).json()["data"]
    assert client.post("/browser/source", headers=AUTH, json=page).status_code == 409
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": saved["id"], "content_text": "허용된 본문",
    }).status_code == 200
    state.seq += 1
    confirmed = client.get("/activity/current").json()["data"]
    assert "pending_browser_id" not in confirmed
    assert confirmed["record_id"] == saved["activity_record_id"]
    assert confirmed["window"]["window_title"] == "공개 자료"
    assert client.get("/privacy").json()["data"]["recording"]["reason"] == "allowed"
    assert [r.window_title for r in store.get_recent_records()] == ["공개 자료"]
    assert not store.get_recent_clipboard_records()

    # 수동 연결은 방문 신호가 없어도 같은 제목의 차단 탭으로 전환된 시점에 이전 ID를 폐기한다.
    denied = source(client, confirmed["record_id"], "https://sub.example.test/private", browser)
    assert denied.status_code == 403
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": saved["id"], "content_text": "차단 탭의 뒤늦은 본문",
    }).status_code == 409
    assert store.get_browser_content_record(saved["id"]).content_text == "허용된 본문"


def test_url_rule_changes_invalidate_pending_and_confirmed_browser_visits(runtime):
    """규칙 추가·해제 시 전환 전 ID와 표식을 재사용하지 않고 해제 후 일반 수집으로 돌아간다."""
    client, state, store, _ = runtime
    first = client.get("/activity/current").json()["data"]["record_id"]
    rules = {"blocked_urls": [{"kind": "domain", "value": "example.test"}]}
    assert client.put("/privacy/blocked-urls", headers=DESKTOP, json=rules).status_code == 200
    state.tick += 4
    assert source(client, first, "https://public.test/allowed").status_code == 409
    marker = client.get("/activity/current").json()["data"]["pending_browser_id"]
    assert client.put("/privacy/blocked-urls", headers=DESKTOP, json={"blocked_urls": []}).status_code == 200
    state.tick += 2
    assert client.post("/browser/source", headers=AUTH, json={
        "browser": "chrome", "url": "https://public.test/allowed", "page_title": "이전 탭",
        "pending_browser_id": marker,
    }).status_code == 409
    current = client.get("/activity/current").json()["data"]
    assert current["record_id"] and current["record_id"] != first
    assert [r.window_title for r in store.get_recent_records()] == [state.title, state.title]


def test_returning_to_same_window_starts_observation_before_next_poll(runtime):
    """OS 주기 조회가 없어도 같은 창에 재진입할 때마다 2초 후 별도 작업과 본문이 남는다."""
    client, state, store, _ = runtime
    for index in range(3):
        if index:
            state.process = "notepad.exe"
            client.get("/activity/current")
            state.tick += 1
            state.process = "chrome.exe"
        marker = begin_visit(client)
        assert len(store.get_recent_browser_source_records()) == index
        if index:
            assert len(store.get_recent_records()) == index
            state.tick += 2
        rid = client.get("/activity/current").json()["data"]["record_id"]
        sid = source(client, rid, visit_id=marker).json()["data"]["id"]
        assert client.post("/browser/content", headers=AUTH, json={
            "browser_source_id": sid, "content_text": f"방문 {index}",
        }).status_code == 200
        state.tick += 1
    rows = read_recent_records(client.get("/records/recent").content)
    assert len(rows) == 3
    for index, row in enumerate(reversed(rows)):
        assert row.primary_material.value == row.browser.url == "https://example.test/a"
        sid = store.get_record_browser(int(row.id)).id
        assert store.get_browser_content_record(sid).content_text == f"방문 {index}"


@pytest.mark.parametrize("elapsed", [2, 1.875])
def test_same_title_navigation_counts_elapsed_dwell_once(runtime, elapsed):
    """주소만 다른 페이지로 넘어가면 서버에서 직접 관측한 2초 중 부족한 시간만 기다린다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    first = source(client, rid).json()["data"]["id"]
    state.tick = 5
    marker = begin_visit(client)
    state.tick += elapsed
    result = source(client, rid, "https://example.test/b", visit_id=marker)
    if elapsed < 2:
        assert result.status_code == 409
        assert result.headers["X-ContextTrace-Visit-Remaining-Ms"] == "125"
        assert len(store.get_recent_records()) == 1
        state.tick = 7
        new_id = client.get("/activity/current").json()["data"]["record_id"]
        result = source(client, new_id, "https://example.test/b")
    assert result.status_code == 200 and result.json()["data"]["activity_record_id"] != rid
    later, earlier = store.get_recent_records()
    assert earlier.ended_at == later.started_at
    assert (earlier.active_duration_ms, later.active_duration_ms) == (5000, 2000)
    assert store.get_record_browser(earlier.id).url == "https://example.test/a"
    assert store.get_record_browser(later.id).url == "https://example.test/b"
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": first, "content_text": "뒤늦은 본문",
    }).status_code == 409


@pytest.mark.parametrize("change", ["another_visit", "expired", "consumed", "window"])
def test_previous_visit_cannot_shorten_new_dwell(runtime, change):
    """창·탭이 달라졌거나 이미 쓴 표식으로는 다음 방문의 체류 시간을 대신할 수 없다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    source(client, rid)
    marker = begin_visit(client)
    state.tick += 2
    if change == "another_visit":
        begin_visit(client)
    elif change == "expired":
        state.tick += 9
    elif change == "consumed":
        assert source(client, rid, visit_id=marker).status_code == 200
    else:
        state.handle = 2
        assert source(client, rid, "https://example.test/b", visit_id=marker).status_code == 409
        assert len(store.get_recent_records()) == 1
        return
    result = source(client, rid, "https://example.test/b", visit_id=marker)
    assert result.status_code == 409 and result.headers["X-ContextTrace-Visit-Remaining-Ms"] == "2000"
    assert len(store.get_recent_records()) == 1


def test_visit_requires_auth_and_collecting_foreground_browser(runtime):
    """미인증 요청, 체류 전 URL, 다른 브라우저 및 수집 중지 상태는 거부한다."""
    client, _, store, _ = runtime
    valid = {"browser": "chrome"}
    assert client.post("/browser/visit", json=valid).status_code in (401, 403)
    assert client.post("/browser/visit", headers=AUTH, json={**valid, "url": "https://example.test"}).status_code == 422
    assert client.post("/browser/visit", headers=AUTH, json={"browser": "edge"}).status_code == 409
    client.put("/privacy/paused", json={"paused": True}, headers=DESKTOP)
    assert client.post("/browser/visit", headers=AUTH, json=valid).status_code == 403
    assert not store.get_recent_browser_source_records()


def docx_bytes(text="가상 문서 본문"):
    """개인정보 없는 실제 DOCX 바이트를 만들어 추출까지 검증한다."""
    output = BytesIO()
    document = Document()
    document.add_paragraph(text)
    document.save(output)
    return output.getvalue()


def test_stable_record_id_updates_and_survives_restart(runtime):
    """수집 중 발급한 ID가 샘플 갱신·종료·DB 재조회 뒤에도 유지된다."""
    client, state, store, tracker = runtime
    first = client.get("/activity/current").json()["data"]
    assert first["record_id"] == "1"
    state.tick = 3
    assert client.get("/activity/current").json()["data"]["record_id"] == first["record_id"]
    assert len(store.get_recent_records()) == 1
    assert store.get_recent_records()[0].active_duration_ms == 3000
    tracker.finish()
    assert len(ActivityStore(store._db_path).get_recent_records()) == 1


@pytest.mark.parametrize("browser,process", [("chrome", "chrome.exe"), ("edge", "msedge.exe")])
def test_link_browser_and_read_through_actual_client_parsers(runtime, browser, process):
    """Chrome/Edge 출처와 본문을 저장하고 기존 Client 파서가 같은 작업으로 읽는지 확인한다."""
    client, state, store, _ = runtime
    if state.process != process:
        state.process = process
        assert client.get("/activity/current").json()["data"]["record_id"] is None
        state.tick += 2
    rid = client.get("/activity/current").json()["data"]["record_id"]
    response = source(client, rid, browser=browser)
    assert response.status_code == 200
    sid = response.json()["data"]["id"]
    assert client.post("/browser/content", headers=AUTH,
        json={"browser_source_id": sid, "content_text": "가상 <b>본문</b>"}).status_code == 200
    records = read_recent_records(client.get("/records/recent").content)
    assert records[0].id == rid
    assert records[0].browser.url == "https://example.test/a"
    # 확장에서 연결한 같은 방문은 최근 기록과 작업 검색에서 같은 ID 한 건으로 보인다.
    results = read_search_results(client.get("/records/search").content, SearchRequest())
    assert results.records == records and not results.has_more
    body = read_record_web_content(client.get("/records/web-content", params={"record_id": rid}).content,
                                   rid, records[0].browser)
    assert body.content.text == "가상 <b>본문</b>"
    assert store.source_record_id("browser", sid) == int(rid)


def test_url_change_with_same_title_keeps_distinct_history(runtime):
    """제목이 같은 두 URL을 별도 작업으로 보존하고 옛 페이지 본문을 새 출처에 붙이지 않는다."""
    client, state, store, _ = runtime
    old_id = client.get("/activity/current").json()["data"]["record_id"]
    first = source(client, old_id).json()["data"]
    client.post("/browser/content", headers=AUTH,
                json={"browser_source_id": first["id"], "content_text": "첫 본문"})
    state.tick = 4
    origin = "chrome-extension://" + "a" * 32
    # 현재 작업 조회에는 인증이 필요 없고, 연결 요청에만 토큰을 보낸다.
    current = client.get("/activity/current", headers={"Origin": origin, "Accept": "application/json"})
    assert current.headers["Access-Control-Allow-Origin"] == origin
    assert current.json()["data"]["record_id"] == old_id
    pending = client.post("/browser/source", headers={**AUTH, "Origin": origin}, json={
        "browser": "chrome", "record_id": old_id, "url": "https://example.test/b", "page_title": "가상 페이지",
    })
    assert pending.status_code == 409 and pending.headers["Access-Control-Allow-Origin"] == origin
    assert pending.json()["error"]["code"] == "BROWSER_VISIT_PENDING"
    assert pending.json()["ok"] is False and pending.json()["data"] is None
    exposed = {item.strip().lower() for item in pending.headers["Access-Control-Expose-Headers"].split(",")}
    assert {"retry-after", "x-contexttrace-visit-start"} <= exposed
    assert pending.headers["Retry-After"] == "2"
    assert pending.headers["X-ContextTrace-Visit-Start"] == client.get("/activity/current").json()["data"]["timing"]["started_at"]
    assert len(store.get_recent_browser_source_records()) == 1
    state.tick += 2
    new_id = client.get("/activity/current").json()["data"]["record_id"]
    assert new_id and new_id != old_id
    second = source(client, new_id, "https://example.test/b").json()["data"]
    assert str(second["activity_record_id"]) != old_id
    assert len(store.get_recent_records()) == 2
    rows = read_recent_records(client.get("/records/recent").content)
    assert {r.browser.url for r in rows} == {"https://example.test/a", "https://example.test/b"}
    assert client.post("/browser/content", headers=AUTH,
        json={"browser_source_id": first["id"], "content_text": "늦은 잘못된 본문"}).status_code == 409
    assert store.get_browser_content_record(first["id"]).content_text == "첫 본문"


@pytest.mark.parametrize("change", ["process", "title", "pause", "wrong_id"])
def test_stale_or_wrong_browser_link_is_rejected(runtime, change):
    """현재 프로세스·창·작업·정책이 달라진 요청은 연결 테이블에 쓰지 않는다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    if change == "process":
        state.process = "word.exe"
    elif change == "title":
        state.title = "다른 창"
    elif change == "pause":
        client.put("/privacy/paused", json={"paused": True}, headers=DESKTOP)
    else:
        rid = "99999"
    denied = source(client, rid)
    assert denied.status_code in (403, 409)
    assert denied.json()["error"]["code"] != "BROWSER_VISIT_PENDING"
    assert "X-ContextTrace-Visit-Start" not in denied.headers and "Retry-After" not in denied.headers
    assert store.get_recent_browser_source_records() == []


def test_duplicate_capture_updates_body_without_duplicate_rows(runtime):
    """같은 페이지 재전송과 본문 갱신은 기존 출처/본문 행을 재사용한다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    sid = source(client, rid).json()["data"]["id"]
    assert source(client, rid).json()["data"]["id"] == sid
    for text in ("이전 본문", "바뀐 본문"):
        assert client.post("/browser/content", headers=AUTH,
            json={"browser_source_id": sid, "content_text": text}).status_code == 200
    assert len(store.get_recent_browser_source_records()) == 1
    assert store.get_browser_content_record(sid).content_text == "바뀐 본문"


def test_repeat_body_poll_preserves_capture_and_index_until_text_changes(runtime):
    """같은 페이지를 재확인할 때마다 저장 시각·검색 근거가 교체되는 회귀를 막는다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    sid = source(client, rid).json()["data"]["id"]
    payload = {"browser_source_id": sid, "content_text": "완성된 안내문"}
    first = client.post("/browser/content", headers=AUTH, json=payload).json()["data"]
    chunks = store.get_search_chunks(first["search_source_id"])
    assert chunks
    repeated = client.post("/browser/content", headers=AUTH, json=payload).json()["data"]
    assert repeated == first
    assert store.get_search_chunks(first["search_source_id"]) == chunks
    # 텍스트가 같아도 잘림 상태가 달라졌다면 실제 갱신으로 처리한다.
    limited = client.post("/browser/content", headers=AUTH, json={**payload, "truncated": True})
    assert limited.status_code == 200 and store.browser_content_truncated(sid)
    # 정책 때문에 색인이 무효화됐다면 같은 본문을 다시 보내도 유효한 색인을 만들어 준다.
    with sqlite3.connect(store._db_path) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("DELETE FROM search_sources WHERE browser_source_id = ?", (sid,))
    restored = client.post("/browser/content", headers=AUTH, json={**payload, "truncated": True}).json()["data"]
    assert store.get_search_chunks(restored["search_source_id"])


@pytest.mark.parametrize("pathname", ["/field-notes", "/field-notes.html"])
def test_return_to_same_page_links_new_task_without_changing_url_path(runtime, pathname):
    """같은 주소와 제목을 다시 보더라도 새 작업에 URL과 해당 방문의 본문을 별도로 등록한다."""
    client, state, _, _ = runtime
    url = "https://example.test" + pathname
    first = client.get("/activity/current").json()["data"]["record_id"]
    first_source = source(client, first, url + "?utm_source=test#top").json()["data"]
    state.process = "notepad.exe"
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick += 3
    other = client.get("/activity/current").json()["data"]["record_id"]
    state.process = "chrome.exe"
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick += 3
    second = client.get("/activity/current").json()["data"]["record_id"]
    assert first != second
    second_source = source(client, second, url + "?utm_source=return#top").json()["data"]
    assert first_source["url"] == second_source["url"] == url
    assert first_source["id"] != second_source["id"]
    posted = client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": second_source["id"], "content_text": "두 번째 방문에 수집한 본문",
    })
    assert posted.status_code == 200
    for rid, sid, has_body in ((first, first_source["id"], False), (second, second_source["id"], True)):
        details = client.get(f"/records/{rid}/materials").json()["data"]
        assert details["primary_material"] == {"kind": "web", "value": url}
        page, = details["web_pages"]
        assert page["id"] == sid and page["has_content"] is has_body
    assert not client.get(f"/records/{other}/materials").json()["data"]["web_pages"]


@pytest.mark.parametrize("selector", ["?v=", "#/viewer/"])
def test_hidden_selectors_preserve_each_visit_and_body_after_restart(runtime, selector):
    """주소 일부를 남기지 않아도 같은 제목·경로의 방문과 본문은 분리하고 반복 전송만 합친다."""
    client, state, store, _ = runtime
    base = "https://example.test/watch"
    rid = client.get("/activity/current").json()["data"]["record_id"]
    visits = []
    for value, body in (("red", "첫 본문"), ("blue", "두 번째 본문")):
        raw = base + selector + value + "&token=hidden-secret"
        marker = begin_visit(client)
        state.tick += 2
        result = source(client, rid, raw, visit_id=marker).json()["data"]
        assert result["url"] == base
        rid, sid = result["activity_record_id"], result["id"]
        assert source(client, rid, raw).json()["data"]["id"] == sid
        assert client.post("/browser/content", headers=AUTH, json={
            "browser_source_id": sid, "content_text": body,
        }).status_code == 200
        visits.append((rid, sid, body))
    assert visits[0][0] != visits[1][0] and visits[0][1] != visits[1][1]
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": visits[0][1], "content_text": "뒤늦은 본문",
    }).status_code == 409
    with sqlite3.connect(store._db_path) as connection:
        dump = "\n".join(connection.iterdump())
        assert "hidden-secret" not in dump and selector + "red" not in dump and selector + "blue" not in dump
    with TestClient(create_app(activity_store=ActivityStore(store._db_path), collection_interval=None)) as reopened:
        for rid, sid, body in visits:
            page, = reopened.get(f"/records/{rid}/materials").json()["data"]["web_pages"]
            assert page["id"] == sid and page["url"] == base and page["url_reduced"] is True
            saved = reopened.get("/records/web-content", params={"record_id": rid, "source_id": sid})
            assert saved.json()["data"]["content"]["text"] == body


@pytest.mark.parametrize("url", ["https://example.test/watch", "https://www.youtube.com/watch?v=Ab-1234_deX"])
def test_tracking_changes_do_not_duplicate_a_complete_link(runtime, url):
    """일반 경로와 공개 영상 주소는 추적 인자가 붙어도 링크와 본문을 그대로 재사용한다."""
    client, _, _, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    sid = source(client, rid, url).json()["data"]["id"]
    raw = url + ("&" if "?" in url else "?") + "utm_source=test&fbclid=hidden"
    assert source(client, rid, raw).json()["data"]["id"] == sid
    page, = client.get(f"/records/{rid}/materials").json()["data"]["web_pages"]
    assert page["url"] == url and "url_reduced" not in page


def test_only_unambiguous_public_video_id_is_preserved_and_still_blockable():
    """호스트·경로·단일 ID가 맞을 때만 영상 주소를 남기고 기존 뷰어 차단 규칙을 유지한다."""
    viewer = "https://www.youtube.com/watch"
    video = "?v=Ab-1234_deX"
    policy = PrivacyPolicy()
    assert policy.sanitize_browser_url(viewer + video + "&token=secret#time") == viewer + video
    for invalid in ("?v=red", video + "&%76=second", video + "&V=second", video + ";other", "?v=12345678901x"):
        assert policy.sanitize_browser_url(viewer + invalid) == viewer
    for other in ("https://www.youtube.com.test/watch", "http://youtube.com/watch",
                  "https://youtube.com:8000/watch", "https://youtube.com/other"):
        assert policy.sanitize_browser_url(other + video) == other
    policy.blocked_urls = [UrlBlockRule("exact", viewer)]
    assert policy.visible_browser_url("chrome", viewer + video) is None


ARTICLE_VIEWER = "https://www.gameple.co.kr/news/articleView.html"


@pytest.mark.parametrize("query", [
    "idxno=123456&idxno=123457", "%69dxno=123456&idxno=123457", "idxno=%32%31",
    "idxno=１２３", "idxno=123456789012345678901", "idxno=token-value", "idxno=",
])
def test_ambiguous_or_non_numeric_article_selector_is_never_persisted(query):
    """단일 공개 기사 번호만 예외로 보존하며 중복·인코딩·민감 값은 남기지 않는다."""
    assert PrivacyPolicy().sanitize_browser_url(ARTICLE_VIEWER + "?" + query) == ARTICLE_VIEWER


def test_article_identity_is_retained_after_navigation_body_capture_and_restart(runtime):
    """같은 제목과 HTML 경로를 쓴 다른 기사도 각자의 번호·작업·본문으로 다시 열린다."""
    client, state, store, _ = runtime
    first = client.get("/activity/current").json()["data"]["record_id"]
    url = ARTICLE_VIEWER + "?idxno=123456"
    sent = source(client, first, ARTICLE_VIEWER + "?utm_source=test&idxno=123456&token=private#position")
    assert sent.status_code == 200 and sent.json()["data"]["url"] == url
    first_source = sent.json()["data"]["id"]
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": first_source, "content_text": "첫 기사 본문",
    }).status_code == 200
    other_url = ARTICLE_VIEWER + "?idxno=123457"
    assert source(client, first, other_url).status_code == 409
    state.tick += 2
    second = client.get("/activity/current").json()["data"]["record_id"]
    second_source = source(client, second, other_url).json()["data"]["id"]
    assert first != second and first_source != second_source
    with TestClient(create_app(activity_store=ActivityStore(store._db_path), collection_interval=None)) as reopened:
        for rid, sid, location in ((first, first_source, url), (second, second_source, other_url)):
            data = reopened.get(f"/records/{rid}/materials").json()["data"]
            assert data["primary_material"] == {"kind": "web", "value": location}
            page, = data["web_pages"]
            assert page["url"] == location and page["id"] == sid
        saved = reopened.get("/records/web-content", params={"record_id": first, "source_id": first_source})
        assert saved.json()["data"]["content"]["page"]["url"] == url
    # 다른 호스트나 뷰어 경로, 일반 HTML에 붙은 같은 키에는 예외를 확대하지 않는다.
    for unrelated in (ARTICLE_VIEWER.replace("gameple.co.kr", "example.test"),
                      ARTICLE_VIEWER.replace(".kr/", ".kr:8080/"),
                      ARTICLE_VIEWER.replace("articleView", "other")):
        assert PrivacyPolicy().sanitize_browser_url(unrelated + "?idxno=123456") == unrelated


def test_ambiguous_article_does_not_get_replaced_by_the_next_article(runtime):
    """번호가 여러 개였던 방문은 주소만 저장됐더라도 다음 방문의 기사로 바꾸지 않는다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    ambiguous = ARTICLE_VIEWER + "?idxno=123&idxno=456"
    sid = source(client, rid, ambiguous).json()["data"]["id"]
    marker = begin_visit(client)
    state.tick += 2
    later = source(client, rid, ARTICLE_VIEWER + "?idxno=789", visit_id=marker).json()["data"]
    assert later["activity_record_id"] != rid and later["id"] != sid
    assert store.get_browser_source_record(sid).url == ARTICLE_VIEWER


def test_live_bare_article_viewer_can_only_be_completed_before_a_body_is_attached(runtime):
    """현재 작업의 빈 뷰어 링크만 보완하고, 이미 본문이 있는 과거 기사의 주소는 추측하지 않는다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    bare = source(client, rid, ARTICLE_VIEWER).json()["data"]["id"]
    full_url = ARTICLE_VIEWER + "?idxno=123456"
    completed = source(client, rid, full_url).json()["data"]
    assert completed["id"] == bare and completed["activity_record_id"] == rid and completed["url"] == full_url
    assert len(client.get(f"/records/{rid}/materials").json()["data"]["web_pages"]) == 1
    state.title = "다른 작업"
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick += 2
    other = client.get("/activity/current").json()["data"]["record_id"]
    prior = source(client, other, ARTICLE_VIEWER).json()["data"]["id"]
    assert client.post("/browser/content", headers=AUTH, json={
        "browser_source_id": prior, "content_text": "출처 확인 전의 본문",
    }).status_code == 200
    assert source(client, other, full_url).status_code == 409
    assert store.get_browser_source_record(prior).url == ARTICLE_VIEWER
    assert store.get_browser_content_record(prior).content_text == "출처 확인 전의 본문"


def test_exact_viewer_block_covers_article_locators(runtime):
    """예전에 뷰어 주소 전체를 차단했다면 숫자 기사 주소를 보존한 뒤에도 차단을 적용한다."""
    client, _, _, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    allow = ARTICLE_VIEWER + "?idxno=123456"
    assert client.put("/privacy/blocked-urls", headers=DESKTOP, json={
        "blocked_urls": [{"kind": "exact", "value": ARTICLE_VIEWER}],
    }).status_code == 200
    assert source(client, rid, allow + "&utm_source=test").status_code == 403


def test_materials_preserve_each_saved_web_body_and_url_only_snapshot_after_restart(runtime):
    """같은 작업·주소의 여러 수집 건에서도 선택한 본문과 URL만 저장한 건을 구분한다."""
    client, state, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    url = "https://example.test/project"
    body_ids = []
    for title in ("첫 제목", "갱신한 제목", "최종 제목"):
        page = client.post("/browser/source", headers=AUTH, json={
            "browser": "chrome", "record_id": rid, "url": url, "page_title": title,
        }).json()["data"]
        assert page["activity_record_id"] == rid
        sid = page["id"]
        body_ids.append(sid)
        if title != "최종 제목":
            stored = client.post("/browser/content", headers=AUTH, json={
                "browser_source_id": sid, "content_text": title + "의 본문",
            })
            assert stored.status_code == 200
    first, second, url_only = body_ids
    state.title = "새 작업"
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick += 2
    other = client.get("/activity/current").json()["data"]["record_id"]
    other_sid = source(client, other).json()["data"]["id"]

    with TestClient(create_app(activity_store=ActivityStore(store._db_path), collection_interval=None)) as reopened:
        materials = reopened.get(f"/records/{rid}/materials").json()["data"]
        assert materials["primary_material"] == {"kind": "web", "value": url}
        assert [(row["id"], row["has_content"]) for row in materials["web_pages"]] == [
            (url_only, False), (second, True), (first, True),
        ]
        endpoint = "/records/web-content"
        latest = reopened.get(endpoint, params={"record_id": rid}).json()["data"]
        assert latest["content"] is None and "source_id" not in latest
        for sid, expected in ((first, "첫 제목의 본문"), (second, "갱신한 제목의 본문"), (url_only, None)):
            selected = reopened.get(endpoint, params={"record_id": rid, "source_id": sid}).json()["data"]
            assert selected["record_id"] == rid and selected["source_id"] == sid
            assert (selected["content"]["text"] if selected["content"] else None) == expected
        for foreign_id in (other_sid, 99999):
            assert reopened.get(endpoint, params={"record_id": rid, "source_id": foreign_id}).status_code == 404
        assert reopened.get(endpoint, params={"record_id": rid, "source_id": 0}).status_code == 422
        assert reopened.put("/privacy/blocked-urls", headers=DESKTOP, json={
            "blocked_urls": [{"kind": "exact", "value": url}],
        }).status_code == 200
        assert reopened.get(endpoint, params={"record_id": rid, "source_id": first}).status_code == 403


def test_link_docx_keeps_exact_path_and_saved_body(runtime):
    """사용자가 명시한 작업과 Windows 경로를 저장하고 실제 Client 상세 계약으로 읽는다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    path = r"C:\가상 자료\연결 문서.docx"
    response = client.post("/documents", headers=DESKTOP,
        data={"record_id": rid, "file_path": path},
        files={"file": ("연결 문서.docx", docx_bytes(), "application/octet-stream")})
    assert response.status_code == 201
    rows = read_recent_records(client.get("/records/recent").content)
    assert rows[0].document.file_path == path
    result = read_record_document_content(
        client.get("/records/document-content", params={"record_id": rid}).content,
        rid, rows[0].document)
    assert result.content.text == "가상 문서 본문"
    assert store.source_record_id("document", response.json()["data"]["id"]) == int(rid)
    # 원본 파일을 다시 읽지 않고 재시작 후에도 같은 저장 내용으로 조회한다.
    restarted = TestClient(create_app(activity_store=ActivityStore(store._db_path),
                                      collection_interval=None))
    assert restarted.get("/records/document-content", params={"record_id": rid}).json() == (
        client.get("/records/document-content", params={"record_id": rid}).json())


@pytest.mark.parametrize("path", ["document.docx", r"C:relative\document.docx",
                                  r"\\?\C:\private\document.docx", r"C:\private\..\document.docx",
                                  r"C:\private\wrong.pdf", r"C:\private\other.docx"])
def test_invalid_document_source_is_not_stored(runtime, path):
    """상대·장치·상위 이동·유형 불일치·다른 이름의 경로를 출처로 저장하지 않는다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    response = client.post("/documents", headers=DESKTOP,
        data={"record_id": rid, "file_path": path},
        files={"file": ("document.docx", docx_bytes(), "application/octet-stream")})
    assert response.status_code == 422
    assert store.get_recent_document_records() == []


@pytest.mark.parametrize("headers", [{}, {**DESKTOP, "Origin": "https://example.test"}])
def test_document_link_requires_desktop_request(runtime, headers):
    """웹 Origin 또는 전용 헤더가 없는 요청은 문서를 기존 작업에 연결하지 못한다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    response = client.post("/documents", headers=headers,
        data={"record_id": rid, "file_path": r"C:\가상\document.docx"},
        files={"file": ("document.docx", docx_bytes(), "application/octet-stream")})
    assert response.status_code == 403
    assert store.get_recent_document_records() == []


def test_deleted_document_target_rolls_back_source(runtime, monkeypatch):
    """업로드 도중 대상 작업이 삭제되면 출처와 연결을 같은 트랜잭션에서 모두 취소한다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]

    def extract_after_delete(path):
        """추출 경계에서 대상 삭제를 재현해 존재 확인 이후의 경쟁 조건을 확인한다."""
        with sqlite3.connect(store._db_path) as connection:
            connection.execute("DELETE FROM activity_records WHERE id = ?", (rid,))
        return "고아 출처로 남으면 안 되는 가상 본문"

    monkeypatch.setattr("backend.app.extract_document_text", extract_after_delete)
    response = client.post("/documents", headers=DESKTOP,
        data={"record_id": rid, "file_path": r"C:\가상\document.docx"},
        files={"file": ("document.docx", docx_bytes(), "application/octet-stream")})
    assert response.status_code == 404
    assert store.get_recent_document_records() == []


def test_browser_wrong_token_never_links_source(runtime):
    """토큰 오류를 작업 연결 이전에 거부해 출처 행도 남기지 않는다."""
    client, _, store, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    response = client.post("/browser/source", headers={"Authorization": "Bearer wrong"},
        json={"record_id": rid, "browser": "chrome", "url": "https://example.test/a",
              "page_title": "가상 페이지"})
    assert response.status_code == 401
    assert store.get_recent_browser_source_records() == []


def test_unlinked_legacy_records_are_not_guessed(runtime):
    """기존 저장 자료와 작업이 같은 시간이어도 FK 없이 자동 연결하지 않는다."""
    client, _, store, _ = runtime
    rid = int(client.get("/activity/current").json()["data"]["record_id"])
    store.save_document_record("old.docx", "예전 본문", "2026-10-22T00:00:00+00:00")
    store.save_browser_source_record("chrome", "https://example.test/a", "가상 페이지",
                                     "2026-10-22T00:00:00+00:00")
    # 구형 DB와 같은 테이블 구성으로 되돌린 뒤 초기화가 원본 행을 보존하는지 확인한다.
    with sqlite3.connect(store._db_path) as connection:
        connection.execute("DROP TABLE record_browser_sources")
        connection.execute("DROP TABLE record_document_sources")
    reopened = ActivityStore(store._db_path)
    assert reopened.get_record_browser(rid) is None
    assert reopened.get_record_document(rid) is None
    assert len(reopened.get_recent_document_records()) == 1
    assert len(reopened.get_recent_browser_source_records()) == 1


@pytest.mark.parametrize("endpoint", ["web-content", "document-content"])
def test_empty_missing_and_large_body_states(runtime, endpoint):
    """저장 본문 없음과 작업 없음은 구분하고 긴 웹 본문은 일부 표시 상태로 전달한다."""
    client, _, _, _ = runtime
    rid = client.get("/activity/current").json()["data"]["record_id"]
    assert client.get(f"/records/{endpoint}?record_id={rid}").json()["data"]["content"] is None
    assert client.get(f"/records/{endpoint}?record_id=999999").status_code == 404
    if endpoint == "web-content":
        sid = source(client, rid).json()["data"]["id"]
        client.post("/browser/content", headers=AUTH,
                    json={"browser_source_id": sid, "content_text": "x" * 60000})
        content = client.get(f"/records/{endpoint}?record_id={rid}").json()["data"]["content"]
        assert content["truncated"] is True
        assert len(content["text"]) == 50000

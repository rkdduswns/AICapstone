"""같은 제목의 과거 방문 자료는 후보를 확인한 작업에만 복구한다."""

import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.app import create_app
from backend.indexing_runtime import prepare_search_index
from backend.privacy import PrivacyPolicy
from shared.activity import ActiveWindow
from shared.browser import UrlBlockRule

URL = "https://www.gameple.co.kr/news/articleView.html?idxno=216746"
TITLE = "자료 검색 - 브라우저"
DESKTOP = {"X-ContextTrace-Client": "desktop"}


def stamp(minute):
    """고정한 기준 시각에서 분 단위로 움직인다."""
    return (datetime(2026, 11, 2, tzinfo=timezone.utc) + timedelta(minutes=minute)).isoformat()


def visit(store, minute=30, *, pid=123, title=TITLE, process="chrome.exe", path=None):
    """동일 브라우저나 다른 창 방문 한 건을 독립된 작업으로 저장한다."""
    window = ActiveWindow("가상 브라우저", process, pid, title, path)
    return store.save_record(window, stamp(minute), stamp(minute + 1), 60000)


def source(store, owner, minute=0, *, page="자료 검색", url=URL, browser="chrome"):
    """방문 때 직접 확인한 출처를 연결한다."""
    return store.save_browser_source_record(browser, url, page, stamp(minute), owner)


def route(record):
    """복구 조회와 적용에 동일한 대상 작업 ID를 지정한다."""
    return f"/records/{record}/browser-recovery"


@pytest.fixture
def runtime(tmp_path):
    """실제 SQLite와 데스크톱 API를 사용하고 운영체제 수집은 끈다."""
    store = ActivityStore(tmp_path / "recovery.db")
    policy = PrivacyPolicy()
    app = create_app(activity_store=store, privacy_policy=policy, collection_interval=None,
                     clipboard_reader=lambda: None)
    with TestClient(app, headers=DESKTOP) as client:
        yield store, policy, client


def test_confirm_latest_body_without_modifying_donor_or_indexing_twice(runtime):
    """후보 조회는 읽기만 하고 복구·삭제·검색 때는 두 방문의 출처가 서로 독립적이다."""
    store, policy, client = runtime
    earlier = visit(store, 0)
    older_id = source(store, earlier)
    donor = visit(store, 10)
    sid = source(store, donor, 10)
    store.save_browser_content_record(sid, "원래 본문", stamp(11), truncated=True)
    target = visit(store)
    path = route(target)
    assert client.get(path).json() == {
        "ok": True, "error": None, "data": {"candidate": {"source_id": sid, "url": URL, "has_content": True}}}
    assert store.get_record_browser(target) is None
    payload = {"source_id": sid, "expected_url": URL, "has_content": True}
    for change in ({"source_id": older_id}, {"expected_url": URL + "1"}, {"has_content": False}):
        assert client.put(path, json={**payload, **change}).status_code == 409
    for _ in range(2):
        assert client.put(path, json=payload).json() == {"ok": True, "error": None, "data": {"linked": True}}
    assert client.get(path).json()["data"]["candidate"] is None
    assert client.put(path, json={**payload, "source_id": older_id}).status_code == 409
    reopened = ActivityStore(store._db_path)
    linked = reopened.get_record_browser(target)
    assert linked.id != sid and linked.captured_at == stamp(10)
    assert reopened.get_record_browser(donor).id == sid
    assert reopened.get_record_browser(target, sid) is None
    assert reopened.primary_materials([target], policy)[target].value == URL
    assert len(reopened.get_recent_browser_source_records()) == 3
    assert reopened.pending_index_materials("fixture") == [("web", sid, donor), ("web", linked.id, target)]
    embedding = SimpleNamespace(
        model_name="fixture", split_passage=lambda text, privacy_policy: [text],
        embed_passages=lambda texts, privacy_policy: [[1.0] + [0.0] * 383 for _ in texts],
    )
    prepare_search_index(reopened, embedding, policy)
    assert reopened.pending_index_materials("fixture") == []
    with sqlite3.connect(store._db_path) as connection:
        chunks = dict(connection.execute(
            "SELECT s.browser_source_id, c.id FROM search_sources s JOIN search_chunks c ON c.search_source_id=s.id"))
    context, metadata = reopened.get_chunk_provenance(chunks[linked.id])
    assert context == str(target) and metadata.started_at == stamp(30)
    assert metadata.captured_at == stamp(11) and metadata.content_truncated
    assert reopened.delete_activity_record(earlier)
    assert reopened.delete_activity_record(donor)
    assert reopened.get_chunk_provenance(chunks[sid]) is None
    assert reopened.get_browser_content_record(linked.id).content_text == "원래 본문"
    assert client.get(route(visit(reopened, 40))).json()["data"]["candidate"] is None
    assert reopened.delete_activity_record(target)
    assert reopened.get_chunk_provenance(chunks[linked.id]) is None
    assert reopened.get_browser_content_record(linked.id) is None


@pytest.mark.parametrize("change", ["pause", "domain", "process", "body", "automatic", "document", "ambiguous", "deleted"])
def test_revalidate_after_preview(runtime, change):
    """미리보기 이후 설정, 본문 또는 직접 수집한 주소가 달라지면 기존 요청을 거절한다."""
    store, policy, client = runtime
    donor = visit(store, 0)
    sid = source(store, donor)
    target = visit(store)
    assert client.get(route(target)).json()["data"]["candidate"]["has_content"] is False
    if change == "pause":
        policy.collection_paused = True
    elif change == "domain":
        policy.blocked_urls = [UrlBlockRule("domain", "gameple.co.kr")]
    elif change == "process":
        policy.blocked_applications.add("CHROME.EXE")
    elif change == "body":
        store.save_browser_content_record(sid, "뒤늦게 확보한 본문", stamp(1))
    elif change == "automatic":
        source(store, target, 30)
    elif change == "document":
        store.save_document_record(r"C:\sample.txt", "기존 자료", stamp(31), activity_record_id=target)
    elif change == "ambiguous":
        source(store, donor, 1, url=URL + "2")
    else:
        assert store.delete_activity_record(donor)
    payload = {"source_id": sid, "expected_url": URL, "has_content": False}
    assert client.put(route(target), json=payload).status_code == 409
    if change != "body":
        assert client.get(route(target)).json()["data"]["candidate"] is None
    assert (store.get_record_browser(target) is not None) == (change == "automatic")


@pytest.mark.parametrize("owner,page,target", [
    ({"pid": 456}, {}, {}), ({}, {}, {"process": "msedge.exe"}), ({"title": "자료 검색 - 다른 창"}, {}, {}),
    ({"process": "other.exe"}, {}, {"process": "other.exe"}), ({}, {"browser": "edge"}, {}),
    ({"title": "[REDACTED] 자료 검색"}, {}, {"title": "[REDACTED] 자료 검색"}),
    ({"title": "자료 검색 - InPrivate"}, {}, {"title": "자료 검색 - InPrivate"}),
    ({"minute": -1440}, {}, {}), ({}, {"minute": 31}, {}), ({}, {"page": "다른 문서"}, {}),
    ({}, {"url": URL.split("?")[0]}, {}), ({}, {"url": "https://example.test/account?token=private"}, {}),
    ({}, {"url": "https://example.test/user%40example.test"}, {}), ({}, {}, {"path": r"C:\docs\local.txt"}),
])
def test_reject_unreliable_matches(runtime, owner, page, target):
    """제목 일부, 프로세스 번호, 주소 하나만 일치해도 되는 것으로 오판하지 않는다."""
    store, _, client = runtime
    source(store, visit(store, **{"minute": 0, **owner}), **page)
    assert client.get(route(visit(store, **target))).json()["data"]["candidate"] is None


@pytest.mark.parametrize("content,minute", [("token=private", 1), ("다음 방문 본문", 45), ("이전 자료", -1)])
def test_edge_url_only(runtime, content, minute):
    """민감하거나 해당 작업 이후 수집된 본문은 복사하지 않는다."""
    store, _, client = runtime
    sid = source(store, visit(store, 0, process="msedge.exe"), browser="edge")
    store.save_browser_content_record(sid, content, stamp(minute))
    target = visit(store, process="msedge.exe")
    assert client.get(route(target)).json()["data"]["candidate"]["has_content"] is False
    payload = {"source_id": sid, "expected_url": URL, "has_content": False}
    assert client.put(route(target), json=payload).status_code == 200
    assert store.get_browser_content_record(store.get_record_browser(target).id) is None


def test_do_not_suggest_a_page_with_an_omitted_selector(runtime):
    """제목이 같아도 상세 주소가 누락된 웹페이지는 다른 작업의 복구 후보로 쓰지 않는다."""
    store, _, client = runtime
    store.save_browser_source_record("chrome", "https://example.test/watch", "자료 검색",
                                     stamp(0), visit(store, 0), url_reduced=True)
    assert client.get(route(visit(store))).json()["data"]["candidate"] is None


def test_desktop_only_and_strict_confirmation(runtime):
    """웹 요청과 후보의 일부 정보만 포함한 요청은 거절한다."""
    store, _, client = runtime
    sid = source(store, visit(store, 0))
    path = route(visit(store))
    for headers in ({"X-ContextTrace-Client": "web"}, {"Origin": "https://example.test"}):
        assert client.get(path, headers=headers).status_code == 403
        assert client.put(path, headers=headers, json={}).status_code == 403
    assert client.put(path, json={"source_id": sid}).status_code == 422
    assert client.put(path, json={"source_id": sid, "expected_url": URL, "has_content": 0}).status_code == 422
    assert client.get(route(0)).status_code == 422
    assert client.get(route(999)).status_code == 404


def test_migrate_existing_source_and_roll_back_failed_copy(runtime):
    """구형 테이블을 보존하고 본문 저장 실패 시 새 URL과 연결까지 모두 되돌린다."""
    store, policy, _ = runtime
    sid = source(store, visit(store, 0))
    store.save_browser_content_record(sid, "기존 자료", stamp(1))
    target = visit(store)
    with sqlite3.connect(store._db_path) as connection:
        connection.execute("ALTER TABLE browser_source_records DROP COLUMN recovered_from_id")
        connection.execute("ALTER TABLE browser_source_records DROP COLUMN url_reduced")
        connection.execute("CREATE TRIGGER fail_recovery BEFORE INSERT ON browser_content_records "
                           "BEGIN SELECT RAISE(ABORT, 'injected'); END")
    migrated = ActivityStore(store._db_path)
    candidate = migrated.browser_recovery(target, policy)
    assert candidate["source_id"] == sid
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        migrated.browser_recovery(target, policy, candidate)
    assert migrated.get_record_browser(target) is None
    assert len(migrated.get_recent_browser_source_records()) == 1
    assert migrated.get_browser_content_record(sid).content_text == "기존 자료"

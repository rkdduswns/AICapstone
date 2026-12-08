"""실제 수집 API로 등록한 첫 연결 자료가 목록과 상세에서 일치하는지 확인한다."""

from pathlib import PureWindowsPath
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from shared.activity import ActiveWindow

AUTH = {"Authorization": "Bearer primary-test-token"}
DESKTOP = {"X-ContextTrace-Client": "desktop"}
URL = "https://example.test/guide"
STAMP = "2026-12-08T09:00:00+00:00"


@pytest.fixture
def runtime(tmp_path):
    """OS 창 감지와 단조 시계만 대체하고 수집·출처 등록·조회에는 실제 SQLite를 쓴다."""
    store = ActivityStore(tmp_path / "primary.db")
    state = SimpleNamespace(tick=0.0, process="chrome.exe", path=None)
    detector = SimpleNamespace(
        get_active_window_handle=lambda: 1, get_process_id=lambda _: 123,
        get_process_name=lambda _: state.process, normalize_app_name=lambda p: p,
        get_window_title=lambda _: "같은 제목",
        get_original_path=lambda *_: state.path,
    )
    tracker = ActivityTracker(detector=detector, clock=lambda: state.tick, store=store)
    with TestClient(create_app(activity_tracker=tracker, activity_store=store, collection_interval=None,
                               clipboard_reader=lambda: None, browser_token="primary-test-token")) as client:
        yield client, state, store


def confirm_visit(client, state):
    """같은 창이 2초 유지됐을 때 서버가 확정한 작업 ID를 가져온다."""
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    state.tick += 2
    record_id = client.get("/activity/current").json()["data"]["record_id"]
    assert record_id
    return record_id


def check_primary(client, record_id, expected):
    """최근 목록, 전체 목록, 상세 자료가 선택한 작업의 같은 첫 자료를 반환해야 한다."""
    for endpoint in ("/records/recent", "/records/timeline"):
        rows = client.get(endpoint).json()["data"]["records"]
        row, = [r for r in rows if str(r["id"]) == record_id]
        assert row["primary_material"] == expected
    materials = client.get(f"/records/{record_id}/materials").json()["data"]
    assert materials["primary_material"] == expected
    return materials


def test_url_only_capture_is_first_even_after_file_link_and_reopen(runtime):
    """본문이 없어도 확장이 보낸 주소 한 건을 즉시 표시하고 차단 후에는 숨긴다."""
    client, state, store = runtime
    record_id = confirm_visit(client, state)
    check_primary(client, record_id, None)
    page = {"record_id": record_id, "browser": "chrome", "url": URL + "?utm=test",
            "page_title": "지침"}
    source = client.post("/browser/source", headers=AUTH, json=page)
    assert source.status_code == 200
    assert source.json()["data"]["activity_record_id"] == record_id
    expected = {"kind": "web", "value": URL}
    materials = check_primary(client, record_id, expected)
    web, = materials["web_pages"]
    assert web["url"] == URL and not web["has_content"]

    # 이후 추가한 로컬 파일은 자신의 자료로 남고 브라우저 방문의 대표 URL을 밀어내지 않는다.
    extra_file = r"C:\자료\메모.txt"
    response = client.put(f"/records/{record_id}/original-file", headers=DESKTOP,
                          json={"previous": None, "file_path": extra_file})
    assert response.status_code == 200
    check_primary(client, record_id, expected)
    old_store = ActivityStore(store._db_path)
    with TestClient(create_app(activity_store=old_store, collection_interval=None)) as other:
        check_primary(other, record_id, expected)
        blocked = other.put("/privacy/blocked-urls", headers=DESKTOP,
                            json={"blocked_urls": [{"kind": "exact", "value": URL}]})
        assert blocked.status_code == 200
        materials = check_primary(other, record_id, {"kind": "file", "value": extra_file})
        assert not materials["web_pages"]


def test_detected_path_is_first_without_extracted_text(runtime, tmp_path):
    """Windows에서 확인한 원본 PDF 경로는 본문 추출 결과를 기다리지 않고 바로 연결한다."""
    client, state, store = runtime
    # 해당 테스트 전용의 존재하지 않는 경로로 본문 확보 실패를 재현한다.
    path = str(PureWindowsPath("C:/", *tmp_path.parts[1:], "지침.pdf"))
    state.process, state.path = "AcroRd32.exe", path
    record_id = confirm_visit(client, state)
    assert store.get_record(int(record_id)).original_file_path == path
    assert not store.get_record_document(int(record_id))
    check_primary(client, record_id, {"kind": "file", "value": path})


def test_independent_old_sources_do_not_become_primary_by_title_or_time(tmp_path):
    """이전 DB에서 독립적으로 저장된 동명 웹 자료와 추출용 사본을 원본으로 추정하지 않는다."""
    path = tmp_path / "legacy.db"
    store = ActivityStore(path)
    window = ActiveWindow("Chrome", "chrome.exe", 42, "지침")
    visit = store.save_record(window, STAMP, STAMP, 2000)
    store.save_browser_source_record("chrome", URL, "지침", STAMP)
    copy = r"C:\GangSearch\documents\내부사본.pdf"
    store.save_document_record(copy, "이전 본문", STAMP, context_id=visit, stored_file_path=copy)
    # 명시적 링크를 가진 별도 기록은 같은 제목·시각의 독립 자료에 영향을 받지 않는다.
    invalid = ActiveWindow("Viewer", "viewer.exe", 7, "잘못된 과거 경로", "보고서.pdf")
    invalid_id = store.save_record(invalid, STAMP, STAMP, 2000)
    linked = store.save_record(window, STAMP, STAMP, 2000)
    first = "https://example.test/first"
    later = "https://example.test/later"
    store.save_browser_source_record("chrome", first, "지침", STAMP, activity_record_id=linked)
    store.save_browser_source_record("chrome", later, "지침", STAMP, activity_record_id=linked)
    with TestClient(create_app(activity_store=ActivityStore(path), collection_interval=None)) as client:
        check_primary(client, str(linked), {"kind": "web", "value": first})
        check_primary(client, str(invalid_id), None)
        materials = check_primary(client, str(visit), None)
        assert len(materials["documents"]) == 1 and not materials["web_pages"]

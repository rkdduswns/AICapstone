"""실제 수집 API로 등록한 첫 연결 자료가 목록과 상세에서 일치하는지 확인한다."""

import sys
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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 전경 창·로컬 파일 경로")
def test_premiere_window_links_existing_project_on_capture_and_reopens_legacy(tmp_path, monkeypatch):
    """현재 창과 과거 제목 모두 같은 실제 프로젝트만 연결하고 편집 표시·조회 순서에 영향받지 않는다."""
    from backend import window_detector
    from backend.privacy import PrivacyPolicy

    project = tmp_path / "편집 - 기준.prproj"
    project.write_bytes(b"synthetic project")
    store = ActivityStore(tmp_path / "premiere.db")
    process = "Adobe Premiere Pro.exe"
    title = f"프리미어 프로 - {project} *"
    window = ActiveWindow("Premiere", process, 23, title)
    old_id = store.save_record(window, STAMP, STAMP, 2500)
    unknown = ActiveWindow("Premiere", process, 23, "프리미어 프로 - 기준.prproj *")
    unknown_id = store.save_record(unknown, STAMP, STAMP, 2500)
    other = ActiveWindow("Chrome", "chrome.exe", 24, title)
    unrelated_id = store.save_record(other, STAMP, STAMP, 2500)
    explicit_id = store.save_record(window, STAMP, STAMP, 2500)
    manual_path = str(tmp_path / "수동 지정.txt")
    assert store.fill_original_file(explicit_id, manual_path)
    policy = PrivacyPolicy(blocked_applications={process.casefold()})
    clock = SimpleNamespace(tick=0)
    monkeypatch.setattr(window_detector, "get_active_window_handle", lambda: 8)
    monkeypatch.setattr(window_detector, "get_process_id", lambda _: 23)
    monkeypatch.setattr(window_detector, "get_process_name", lambda _: process)
    monkeypatch.setattr(window_detector, "get_window_title", lambda _: title)
    monkeypatch.setattr(window_detector, "is_gangsearch_window", lambda _: False)
    tracker = ActivityTracker(detector=window_detector, clock=lambda: clock.tick, store=store)
    expected = {"kind": "file", "value": str(project)}
    with TestClient(create_app(activity_tracker=tracker, privacy_policy=policy,
                               collection_interval=None)) as client:
        check_primary(client, str(old_id), None)
        assert store.get_record(old_id).original_file_path is None
        assert client.put("/privacy/blocked-processes", headers=DESKTOP,
                          json={"blocked_processes": []}).status_code == 200
        check_primary(client, str(old_id), expected)
        assert store.get_record(old_id).original_file_path == str(project)
        check_primary(client, str(explicit_id), {"kind": "file", "value": manual_path})
        check_primary(client, str(unknown_id), None)
        check_primary(client, str(unrelated_id), None)
        active = confirm_visit(client, clock)
        check_primary(client, active, expected)
    reopened = ActivityStore(store._db_path)
    assert reopened.get_record(int(active)).original_file_path == str(project)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows COM 문서 창")
@pytest.mark.parametrize("process", ["powerpnt.exe", "excel.exe", "winword.exe"])
def test_office_basename_uses_only_foreground_document_window(process, tmp_path, monkeypatch):
    """제목에 이름만 있는 문서는 실행 중인 Office 문서 창이 일치할 때만 원본을 얻는다."""
    from win32com import client as com

    from backend import window_detector
    from backend.privacy import PrivacyPolicy

    suffix = {"powerpnt.exe": ".pptx", "excel.exe": ".xlsx", "winword.exe": ".docx"}[process]
    path = tmp_path / ("테스트 자료" + suffix)
    path.touch()
    document = SimpleNamespace(Path=str(tmp_path), FullName=str(path))
    window = SimpleNamespace(Hwnd=9, ActiveSheet=SimpleNamespace(Parent=document),
                             Presentation=document, Document=document)
    title = path.name
    monkeypatch.setattr(com, "GetActiveObject", lambda _: SimpleNamespace(ActiveWindow=window))
    monkeypatch.setattr(window_detector, "get_active_window_handle", lambda: 9)
    monkeypatch.setattr(window_detector, "get_window_title", lambda _: title)
    assert window_detector.get_original_path(9, process, title, PrivacyPolicy()) == str(path)
    window.Hwnd = 11
    assert window_detector.get_original_path(9, process, title, PrivacyPolicy()) is None


@pytest.mark.skipif(sys.platform != "win32", reason="한글 COM 문서 창")
def test_hwp_running_instance_checks_window_before_reading_document(tmp_path, monkeypatch):
    """여러 한글 인스턴스 중 현재 창의 활성 문서만 얻고 나머지 창에는 문서를 요청하지 않는다."""
    import pythoncom
    from win32com import client as com

    from backend import window_detector
    from backend.privacy import PrivacyPolicy

    path = tmp_path / "기획안.hwpx"
    path.touch()
    title = path.name + " - 한글"
    doc = SimpleNamespace(Path=str(tmp_path), FullName=str(path))
    active = SimpleNamespace(WindowHandle=9, XHwpDocuments=SimpleNamespace(Active_XHwpDocument=doc))
    windows = [SimpleNamespace(WindowHandle=6), active]
    monikers = [SimpleNamespace(GetDisplayName=lambda *_: "!HwpObject.110.1") for _ in windows]

    def get_object(moniker):
        window = windows[next(i for i, item in enumerate(monikers) if item is moniker)]
        return SimpleNamespace(QueryInterface=lambda _: SimpleNamespace(
            XHwpWindows=SimpleNamespace(Active_XHwpWindow=window)))

    monkeypatch.setattr(pythoncom, "GetRunningObjectTable", lambda: SimpleNamespace(
        EnumRunning=lambda: monikers, GetObject=get_object))
    monkeypatch.setattr(com, "Dispatch", lambda instance: instance)
    monkeypatch.setattr(window_detector, "get_active_window_handle", lambda: 9)
    monkeypatch.setattr(window_detector, "get_window_title", lambda _: title)
    assert window_detector.get_original_path(9, "Hwp.exe", title, PrivacyPolicy()) == str(path)
    active.WindowHandle = 10
    assert window_detector.get_original_path(9, "Hwp.exe", title, PrivacyPolicy()) is None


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

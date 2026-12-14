"""Qt Client를 가상 HTTP 응답 대신 실제 FastAPI·추적기·SQLite에 연결한다."""

import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from docx import Document
from PySide6.QtCore import QSettings, Qt, QUrl
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from client.application_window import ApplicationWindow
from client.documents_client import DocumentsClient
from client.onboarding import SetupDialog, extension_folder, unpacked_extension_id
from client.record_details import RecordDetailsDialog
from client.window import MainWindow
from shared.activity import ActiveWindow


@pytest.fixture(scope="module")
def app():
    """Qt 이벤트 루프를 모듈 동안 유지한다."""
    instance = QApplication.instance() or QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


def wait_for(app, condition, timeout=8):
    """실제 HTTP 콜백이 진행되도록 이벤트를 처리하며 조건을 기다린다."""
    deadline = time.monotonic() + timeout
    while not condition():
        app.processEvents()
        if time.monotonic() >= deadline:
            pytest.fail("실제 Backend 응답을 기다리는 중 시간 초과")
        time.sleep(0.005)
    app.processEvents()


@pytest.fixture
def live_backend(tmp_path):
    """운영체제 감지만 가상화하고 실제 Uvicorn 서버를 예약한 loopback 소켓에서 연다."""
    state = SimpleNamespace(process="chrome.exe", title="가상 조사 자료", tick=0.0)
    detector = SimpleNamespace(
        get_active_window_handle=lambda: 1, get_process_id=lambda handle: 42,
        get_process_name=lambda pid: state.process, normalize_app_name=lambda name: name,
        get_window_title=lambda handle: state.title,
    )
    store = ActivityStore(tmp_path / "activity.db")
    tracker = ActivityTracker(
        detector=detector, store=store, clock=lambda: state.tick,
        now=lambda: datetime(2026, 10, 21, tzinfo=timezone.utc) + timedelta(seconds=state.tick),
    )
    backend = create_app(activity_tracker=tracker, activity_store=store, collection_interval=None,
                         clipboard_reader=lambda: "가상 복사 원문", browser_token="live-test-token")
    server = uvicorn.Server(uvicorn.Config(backend, log_level="warning", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while not server.started:
            assert thread.is_alive(), "Backend가 시작 전에 종료됐습니다."
            assert time.monotonic() < deadline
            time.sleep(0.005)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                # 실제 API로 첫 관측과 수집 시점을 구분한 뒤 Qt 목록을 연다.
                assert client.get("/activity/current").json()["data"]["record_id"] is None
                state.tick = 2.0
                assert client.get("/activity/current").json()["data"]["record_id"]
            yield port, state, store
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()


def test_installer_sets_privacy_model_and_confirms_browser(app, live_backend, tmp_path, monkeypatch):
    """실제 Qt·HTTP·DB를 사용해 설정값과 브라우저 최종 승인이 모두 확인된 경우만 완료한다."""
    port, _, _ = live_backend
    settings = QSettings(str(tmp_path / "setup.ini"), QSettings.Format.IniFormat)
    opened, models = [], []
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr("client.onboarding.open_setup_browser",
                        lambda browser, link, profile: opened.append((browser, urlsplit(link))) or True)
    dialog = SetupDialog(port, settings)
    dialog.model_choice.connect(models.append)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as api:
        desktop = {"X-ContextTrace-Client": "desktop"}
        api.put("/privacy/paused", headers=desktop, json={"paused": True}).raise_for_status()
        dialog.show()
        wait_for(app, lambda: dialog.mode == "ready")
        assert not dialog.activity.isChecked() and not dialog.clipboard.isChecked()
        dialog._select_all()
        dialog.browser.setCurrentText("Edge")
        for allowed in (False, True):
            dialog.apply_button.click()
            wait_for(app, lambda: dialog.mode == "browser")
            assert not settings.value("complete", False, type=bool)
            browser, location = opened[-1]
            ext_id = unpacked_extension_id(extension_folder())
            assert browser == "Edge" and location.hostname == "127.0.0.1" and location.port == port
            assert parse_qs(location.query) == {"extension": [ext_id]}
            current = api.get("/privacy").json()["data"]["settings"]
            assert current["clipboard_enabled"] and not current["paused"] and models[-1] is True
            origin = {"Origin": "chrome-extension://" + ext_id}
            grant = api.post("/browser/setup/claim", headers=origin, json={"code": location.fragment}).raise_for_status()
            choices = grant.json()["data"]
            assert choices["collect_urls"] is True and choices["collect_body"] is True
            api.post("/browser/setup/complete", headers=origin,
                     json={"receipt": choices["receipt"], "granted": allowed}).raise_for_status()
            dialog._poll()
            wait_for(app, lambda: dialog.mode == "ready")
            assert settings.value("complete", False, type=bool) is allowed
        assert opened[0][1].fragment != opened[1][1].fragment
        assert set(settings.allKeys()) == {"browser", "ollama", "complete"}
    dialog.close()


def test_manager_and_setup_keep_selected_profile_and_pending_grant(app, live_backend, tmp_path, monkeypatch):
    """다른 창에서 마지막 사용 프로필을 바꿔도 마법사에서 선택한 프로필과 연결 탭을 유지한다."""
    import json

    port, _, _ = live_backend
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "Google/Chrome/User Data"
    cache = {"Default": {"name": "개인"}, "Profile 2": {"name": "작업"}, "Profile 5": {"name": "개인"}}
    for folder in cache:
        (root / folder).mkdir(parents=True)
        (root / folder / "Preferences").write_text("{}")

    def last_used(folder):
        profile = {"info_cache": cache, "last_used": folder}
        (root / "Local State").write_text(json.dumps({"profile": profile}), encoding="utf-8")

    last_used("Profile 2")
    opened = []
    monkeypatch.setattr("client.onboarding.open_setup_browser",
                        lambda browser, link, profile: opened.append((browser, urlsplit(link), profile)) or True)
    settings = QSettings(str(tmp_path / "setup.ini"), QSettings.Format.IniFormat)
    dialog = SetupDialog(port, settings)
    dialog.show()
    wait_for(app, lambda: dialog.mode == "ready")
    assert dialog.profile.count() == 0
    dialog.web.setCurrentIndex(1)
    assert dialog.profile.currentData() == "Profile 2"
    assert dialog.profile.count() == 3 and dialog.profile.isVisible()
    dialog.browser.setCurrentText("Edge")
    assert dialog.profile.currentData() is None and not dialog.profile.isVisible()
    dialog.browser.setCurrentText("Chrome")
    dialog.profile.setCurrentIndex(dialog.profile.findData("Profile 5"))
    dialog.web.setCurrentIndex(2)
    dialog.apply_button.click()
    wait_for(app, lambda: dialog.mode == "browser")
    assert not dialog.profile.isEnabled() and dialog.manage_button.isEnabled()
    last_used("Default")
    dialog.manage_button.click()
    assert [row[2] for row in opened] == ["Profile 5", "Profile 5"]
    (_, setup, _), (browser, manager, _) = opened
    assert browser == "Chrome" and setup.fragment and not manager.fragment
    assert manager.netloc == setup.netloc and manager.path == setup.path == "/browser/setup"
    assert parse_qs(manager.query) == {**parse_qs(setup.query), "manager": ["chrome"]}
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as api:
        assert "chrome://extensions/" in api.get(manager.geturl()).raise_for_status().text
        status = api.get("/browser/setup/status", headers={"X-ContextTrace-Client": "desktop"})
        assert status.json()["data"]["state"] == "waiting"
    assert dialog.mode == "browser" and dialog.poll.isActive()
    dialog.close()


@pytest.fixture
def window(app, live_backend):
    """서버보다 먼저 창과 모든 요청을 종료해 늦은 응답이 다음 테스트에 섞이지 않게 한다."""
    widget = MainWindow(live_backend[0])
    widget.activity.poll_timer.setInterval(20)
    widget.privacy.client.poll_timer.setInterval(20)
    widget.show()
    try:
        widget.check()
        wait_for(app, lambda: widget.privacy.state is not None and widget.application.text() != "—")
        yield widget
    finally:
        widget.close()
        app.processEvents()


@pytest.fixture
def compact_window(app, live_backend):
    """일반 실행의 작은 창에서 시작해 같은 관리 인스턴스와 실제 서버를 연결한다."""
    widget = ApplicationWindow(live_backend[0])
    widget.management.activity.poll_timer.setInterval(20)
    widget.management.privacy.client.poll_timer.setInterval(20)
    widget.show()
    app.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        app.processEvents()


@pytest.fixture
def pick_docx(monkeypatch, tmp_path):
    """파일 선택기와 OS 경로만 대체하고 실제 Qt 업로드·보호 검사·본문 추출을 거친다."""
    def prepare(editor, name, text):
        path = tmp_path / name
        document = Document()
        document.add_paragraph(text)
        document.save(path)
        source_path = "C:\\가상 자료\\" + name
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
        # Linux의 QFile에는 실제 임시 파일을, API의 출처 필드에는 실제 형식의 Windows 경로를 준다.

        def upload(local_path, record_id, **options):
            return DocumentsClient.upload(editor.documents, local_path, record_id,
                                          source_path=source_path, **options)

        monkeypatch.setattr(editor.documents, "upload", upload)
        return source_path
    return prepare


def test_compact_shell_document_link_preserves_source_and_returns_small(
    app, compact_window, live_backend, pick_docx,
):
    """소형 창에서 선택한 작업에 원본을 지정하고 본문·작업 ID·화면 복귀를 확인한다."""
    shell = compact_window
    initial_size = shell.size()
    management = shell.management
    assert shell.search.isVisible() and not management.isVisible()
    query = "가상 자료의 저장 기준을 찾아줘"
    shell.search.query.setText(query)
    shell.search.connection_button.click()
    assert management.button.isVisible() and not management.isVisible()
    management.button.click()
    wait_for(app, lambda: shell.search.connection_button.text() == "연결됨")
    assert "연결됨" in management.status.text() and shell.size() == initial_size
    shell.search.connection_button.click()

    recent = management.recent
    shell.management_actions[management.tabs.indexOf(recent)].trigger()
    wait_for(app, lambda: bool(recent.records) and recent.attach_button.isEnabled())
    record_id = int(recent.records[recent.table.currentRow()].id)
    text = "작업에 명시적으로 연결한 가상 <b>문서 원문</b>"
    source_path = pick_docx(recent.original, "소형 창 연결.docx", text)
    recent.manual_button.click()
    assert recent.attach_button.isVisible() and recent.sources.url.isVisible()
    recent.attach_button.click()
    wait_for(app, lambda: any(row.id == str(record_id) and row.original_file_path == source_path
                              for row in recent.records))
    saved = live_backend[2].get_record_document(record_id)
    assert saved.extracted_text == text and saved.original_file_path == source_path
    assert live_backend[2].source_record_id("document", saved.id) == record_id
    recent.detail_tabs.setCurrentWidget(recent.document_content)
    wait_for(app, lambda: recent.document_content.text.toPlainText() == text)
    assert source_path in recent.document_content.source.toPlainText()
    assert recent.document_content.record_id == str(record_id)

    shell.back_button.click()
    app.processEvents()
    assert shell.management is management and not management.isVisible()
    assert shell.search.isVisible() and shell.search.query.text() == query
    assert shell.size() == initial_size
    assert shell.search.connection_button.text() == "연결됨"


def test_real_activity_pause_resume_and_program_block(app, window):
    """UI의 버튼과 설정 입력이 실제 보호 판정에 반영되고 새 상태를 Client가 수신한다."""
    assert window.application.text() == "chrome.exe"
    window.privacy.toggle.click()
    wait_for(app, lambda: "일시정지" in window.collection_status.text())
    assert window.application.text() == "—"
    wait_for(app, lambda: window.privacy.toggle.isEnabled())
    window.privacy.toggle.click()
    wait_for(app, lambda: window.application.text() == "chrome.exe")
    window.privacy.editor.setPlainText("chrome.exe")
    wait_for(app, lambda: window.privacy.apply_button.isEnabled())
    window.privacy.apply_button.click()
    wait_for(app, lambda: "수집 차단" in window.collection_status.text())
    assert window.application.text() == "—"


def test_recent_records_and_clipboard_read_real_storage(app, window, live_backend):
    """실제 수집→창 전환→저장→Qt 조회까지 원문과 작업 ID가 보존되는지 확인한다."""
    _, state, store = live_backend
    window.privacy.client.set_clipboard_enabled(True)
    wait_for(app, lambda: window.privacy.state is not None
             and window.privacy.state.settings.clipboard_enabled is True)
    wait_for(app, lambda: len(store.get_recent_clipboard_records()) == 1)
    state.process, state.tick = "word.exe", 2.0
    wait_for(app, lambda: window.application.text() == "word.exe")
    received = []
    window.recent.client.records_received.connect(received.append)
    window.tabs.setCurrentWidget(window.recent)
    wait_for(app, lambda: bool(received))
    record = next(row for row in received[0] if row.process_name == "chrome.exe")
    assert record.active_duration_ms == 2000
    # 실제 저장 ID로 별도의 Qt 클라이언트에서도 같은 복사 내용을 조회한다.
    from client.clipboard_client import ClipboardClient

    client = ClipboardClient(live_backend[0], window)
    entries = []
    client.entries_received.connect(entries.append)
    client.fetch(record.id)
    wait_for(app, lambda: bool(entries))
    assert entries[0].entries[0].text == "가상 복사 원문"
    client.close()


def test_history_reselecting_file_updates_the_same_record(app, window, live_backend, pick_docx):
    """전체 기록에서 같은 파일을 다시 지정하면 해당 작업의 기존 본문이 교체된다."""
    history = window.history
    window.tabs.setCurrentWidget(history)
    history.refresh()
    # 새 목록이 도착하면 기존 QListWidgetItem이 삭제된다. 비동기 경계를 넘길 값은 ID뿐이다.
    wait_for(app, lambda: history.list_client.reply is None and history.activities.currentItem() is not None)
    record_id = history.activities.currentItem().data(Qt.ItemDataRole.UserRole)
    history.options.click()
    assert history.file_button.isVisible()
    changed, failures = [], []
    history.original.failed.connect(failures.append)
    history.original.changed.connect(lambda rid, path: changed.append((rid, path)))
    for text in ("이전 본문", "수정한 가상 <b>본문</b>"):
        source_path = pick_docx(history.original, "수정할 문서.docx", text)
        changed.clear()
        history.file_button.click()
        wait_for(app, lambda: bool(changed or failures))
        assert not failures
        assert changed == [(record_id, source_path)]
        assert live_backend[2].get_record_document(record_id).extracted_text == text
    assert len(live_backend[2].get_recent_document_records()) == 1
    item = history.activities.currentItem()
    assert item.data(Qt.ItemDataRole.UserRole) == record_id
    history.activities.itemDoubleClicked.emit(item)
    dialog = history.findChild(RecordDetailsDialog)
    assert dialog.record_id == str(record_id)
    dialog.tabs.setCurrentWidget(dialog.doc)
    wait_for(app, lambda: text in dialog.doc.toPlainText())
    assert source_path in dialog.doc.toPlainText()
    wait_for(app, lambda: "chrome.exe" in dialog.info.toPlainText() and "PID 42" in dialog.info.toPlainText())
    dialog.close()


@pytest.mark.parametrize("paused", [True, False])
def test_file_selection_denied_by_privacy(app, window, live_backend, pick_docx, paused):
    """선택한 파일 업로드가 실제 403이면 원본 및 본문을 추가하지 않는다."""
    recent = window.recent
    window.tabs.setCurrentWidget(recent)
    wait_for(app, lambda: bool(recent.records) and recent.attach_button.isEnabled())
    record_id = int(recent.records[recent.table.currentRow()].id)
    if paused:
        window.privacy.client.set_paused(True)
        wait_for(app, lambda: window.privacy.state is not None and window.privacy.state.settings.paused)
    pick_docx(recent.original, "가상.docx", "가상 자료" if paused else "password=synthetic-denied")
    errors, changes = [], []
    recent.original.documents.failed.connect(lambda reason, status: errors.append((reason, status)))
    recent.original.changed.connect(lambda *change: changes.append(change))
    recent.manual_button.click()
    recent.attach_button.click()
    wait_for(app, lambda: bool(errors))
    assert errors == [("http", 403)] and changes == []
    assert "문서 저장이 거부" in recent.status.text()
    assert "synthetic-denied" not in recent.status.text()
    assert live_backend[2].get_recent_document_records() == []
    assert live_backend[2].get_record(record_id).original_file_path is None


def test_recover_previous_visit_only_after_confirming_selected_task(app, window, live_backend, monkeypatch):
    """확인을 취소하거나 작업을 바꾸면 복구하지 않고, 승인하면 선택한 작업에만 복사한다."""
    _, state, store = live_backend
    browser = ActiveWindow("chrome.exe", "chrome.exe", 42, state.title)
    url = "https://example.test/notes"
    first = store.save_browser_source_record("chrome", url, state.title, "2026-10-21T00:00:02Z", 1)
    store.save_browser_content_record(first, "이전 방문 원문", "2026-10-21T00:00:03Z")
    second = store.save_record(browser, "2026-10-21T00:00:04Z", "2026-10-21T00:00:07Z", 3000)
    history = window.history
    window.tabs.setCurrentWidget(history)
    history.refresh()
    wait_for(app, lambda: history.activities.count() == 2)
    history.activities.setCurrentRow(0)
    wait_for(app, history.recovery.isVisible)

    def cancel(_parent, _title, message, *_):
        assert url in message and "본문" in message and f"#{second}" in message
        return QMessageBox.StandardButton.No

    def select_another(*_):
        history.activities.setCurrentRow(1)
        return QMessageBox.StandardButton.Yes

    for action in (cancel, select_another):
        monkeypatch.setattr(QMessageBox, "question", action)
        history.recovery.click()
        assert history.recovery.write.reply is None and store.get_record_browser(second) is None
    assert not history.recovery.isVisible()
    history.activities.setCurrentRow(0)
    wait_for(app, history.recovery.isVisible)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    history.recovery.click()
    wait_for(app, lambda: url in history.material_urls and history.material_record_id == second)
    assert not history.recovery.isVisible() and history.activities.currentRow() == 0
    assert store.get_record_browser(1).id == first
    copy = store.get_record_browser(second)
    assert copy.id != first and copy.url == url
    assert store.get_browser_content_record(copy.id).content_text == "이전 방문 원문"


@pytest.mark.parametrize("view", ["history", "recent"])
@pytest.mark.parametrize("already_linked", [True, False])
def test_revisited_browser_record_gets_late_link_without_reopening(app, window, live_backend, view, already_linked):
    """같은 창·제목의 두 번째 작업만 늦게 연결돼도 목록과 선택을 직접 갱신한다."""
    store = live_backend[2]
    browser = ActiveWindow("chrome.exe", "chrome.exe", 42, "가상 조사 자료")
    previous = "https://example.test/first"
    store.save_browser_source_record("chrome", previous, browser.window_title, "2026-10-21T00:00:02Z", 1)
    when = "2026-10-21T00:00:04Z"
    another = store.save_record(browser, when, "2026-10-21T00:00:06Z", 2000)
    address = "https://example.test/revisited"
    if already_linked:
        source = store.save_browser_source_record("chrome", address, browser.window_title, when, another)
    listing = getattr(window, view)
    listing.pending_browser.retry.setInterval(300)
    window.tabs.setCurrentWidget(listing)
    if view == "history":
        listing.refresh()
        wait_for(app, lambda: listing.activities.count() == 2 and listing.material_client.reply is None)
        listing.activities.setCurrentRow(1)
        wait_for(app, lambda: listing.material_record_id == 1)

        def link_at(row):
            return listing.activities.item(row).toolTip()
    else:
        wait_for(app, lambda: len(listing.records) == 2)
        listing.table.selectRow(1)

        def link_at(row):
            return listing.table.item(row, 4).text()

    if not already_linked:
        assert link_at(0) in ("", "—") and link_at(1) == previous
        source = store.save_browser_source_record("chrome", address, browser.window_title, when, another)
    wait_for(app, lambda: address == link_at(0), timeout=3)
    assert link_at(1) == previous
    assert listing.selection_label.text() == "선택한 작업 #1"
    if view == "history":
        listing.activities.setCurrentRow(0)
        wait_for(app, lambda: address in listing.material_urls)
    else:
        listing.table.selectRow(0)
        wait_for(app, lambda: listing.web_content.loaded)
        assert listing.open_url_button.isEnabled() and address in listing.detail.toPlainText()
    store.save_browser_content_record(source, "재방문 본문", "2026-10-21T00:00:07Z")
    if view == "history":
        wait_for(app, lambda: bool(listing.materials.body_targets), timeout=3)
    else:
        wait_for(app, lambda: listing.web_content.text.toPlainText() == "재방문 본문", timeout=3)
    assert not listing.pending_browser.retry.isActive()


@pytest.mark.parametrize("kind", ["web", "file"])
def test_late_source_updates_open_detail_and_reopened_record(app, window, live_backend, tmp_path, kind):
    """목록과 상세를 연 뒤 도착한 출처가 보이고, 다시 열면 HTTP 응답 전에도 링크가 보인다."""
    if kind == "web":
        listing = window.recent
        window.tabs.setCurrentWidget(listing)
        wait_for(app, lambda: listing.table.currentRow() >= 0)
        def open_detail():
            listing.table.cellDoubleClicked.emit(listing.table.currentRow(), 0)
        def source_in_list(value):
            return listing.table.item(listing.table.currentRow(), 4).text() == value
    else:
        listing = window.history
        window.tabs.setCurrentWidget(listing)
        wait_for(app, lambda: listing.activities.currentItem() is not None)
        def open_detail():
            listing.activities.itemDoubleClicked.emit(listing.activities.currentItem())
        def source_in_list(value):
            return value in listing.activities.currentItem().text()
    open_detail()
    dialog = listing.findChild(RecordDetailsDialog)
    dialog.material_timer.setInterval(30)
    dialog.tabs.setCurrentWidget(dialog.materials)
    wait_for(app, lambda: "연결된 자료가 없습니다" in dialog.materials.toPlainText())
    with httpx.Client(base_url=f"http://127.0.0.1:{live_backend[0]}", trust_env=False) as client:
        if kind == "web":
            source = "https://example.test/late-source"
            response = client.post("/browser/source", headers={"Authorization": "Bearer live-test-token"},
                                   json={"browser": "chrome", "record_id": dialog.record_id,
                                         "page_title": "가상 조사 자료", "url": source})
        else:
            path = tmp_path / "가상 원본.txt"
            path.write_text("자료", encoding="utf-8")
            source = str(path)
            response = client.put(f"/records/{dialog.record_id}/original-file",
                                  headers={"X-ContextTrace-Client": "desktop"},
                                  json={"file_path": source, "previous": None})
        assert response.status_code == 200
    wait_for(app, lambda: source in dialog.materials.toPlainText() and source_in_list(source))
    assert dialog.info.toPlainText().startswith("연결 자료 1 · " + source)
    dialog.close()
    wait_for(app, lambda: listing.findChild(RecordDetailsDialog) is None)
    open_detail()
    reopened = listing.findChild(RecordDetailsDialog)
    reopened.tabs.setCurrentWidget(reopened.materials)
    assert source in reopened.materials.toPlainText() and reopened.materials.targets


def test_browser_capture_reaches_recent_web_detail(app, window, live_backend, monkeypatch):
    """실제 브라우저 수신 HTTP에 보낸 출처와 본문을 Qt 상세 화면까지 같은 ID로 조회한다."""
    with httpx.Client(base_url=f"http://127.0.0.1:{live_backend[0]}", trust_env=False) as client:
        rid = client.get("/activity/current").json()["data"]["record_id"]
        headers = {"Authorization": "Bearer live-test-token"}
        response = client.post("/browser/source", headers=headers,
            json={"browser": "chrome", "record_id": rid, "page_title": "가상 조사 자료",
                  "url": "https://example.test/research?private=query"})
        assert response.status_code == 200
        sid = response.json()["data"]["id"]
        assert client.post("/browser/content", headers=headers,
            json={"browser_source_id": sid, "content_text": "저장한 가상 웹 <b>본문</b>",
                  "truncated": False}
        ).status_code == 200
    url = "https://example.test/research"
    window.history.refresh()
    wait_for(app, lambda: url in window.history.material_urls)
    window.tabs.setCurrentWidget(window.recent)
    wait_for(app, lambda: any(row.id == rid and row.browser is not None
                             for row in window.recent.records))
    index = next(i for i, row in enumerate(window.recent.records) if row.id == rid)
    window.recent.table.selectRow(index)
    window.recent.detail_tabs.setCurrentWidget(window.recent.web_content)
    wait_for(app, lambda: window.recent.web_content.text.toPlainText()
             == "저장한 가상 웹 <b>본문</b>")
    assert "https://example.test/research" in window.recent.web_content.source.toPlainText()
    assert "private=query" not in window.recent.web_content.source.toPlainText()

    # 더블클릭 창은 실제 열기 동작도 저장된 주소를 명시적으로 누른 경우에만 수행한다.
    opened = []
    monkeypatch.setattr("client.material_links.QDesktopServices.openUrl",
                        lambda url: opened.append(url.toString()) or True)
    window.recent.table.cellDoubleClicked.emit(index, 0)
    dialog = window.recent.findChild(RecordDetailsDialog)
    dialog.tabs.setCurrentWidget(dialog.materials)
    wait_for(app, lambda: url in dialog.materials.toPlainText())
    assert opened == [] and f'href="{url}"' in dialog.materials.toHtml()
    dialog.materials.anchorClicked.emit(QUrl(url))
    assert opened == [url]
    # 규칙이 적용되면 열린 상세 창과 옛 본문·링크를 폐기하고 같은 작업을 다시 표시한다.
    closed = []
    dialog.finished.connect(closed.append)
    window.privacy.block_url(url)
    wait_for(app, lambda: closed and "URL 차단을 적용" in window.block_notice.text()
             and window.recent.loaded and window.history.material_record_id == int(rid))
    selected = window.recent.records[window.recent.table.currentRow()]
    assert selected.id == rid and selected.browser is None
    assert not window.recent.web_content.open_button.isEnabled()
    assert not window.recent.web_content.text.toPlainText()
    assert url not in window.recent.detail.toPlainText()
    assert not window.history.material_urls and url not in window.history.materials.toPlainText()

    # 차단 후 저장 본문 조회와 같은 페이지의 재수집도 실제 서버가 거절한다.
    with httpx.Client(base_url=f"http://127.0.0.1:{live_backend[0]}", trust_env=False) as client:
        assert client.get("/records/web-content", params={"record_id": rid}).status_code == 403
        retry = client.post("/browser/source", headers=headers, json={
            "browser": "chrome", "record_id": rid, "page_title": "가상 조사 자료", "url": url + "?next=1",
        })
        assert retry.status_code == 403


def test_linked_body_actions_read_the_selected_capture(app, window, live_backend, monkeypatch):
    """같은 작업·주소에 본문 두 개와 URL만 있는 자료를 두고 클릭한 출처의 원문만 연다."""
    history = window.history
    window.tabs.setCurrentWidget(history)
    wait_for(app, lambda: history.activities.currentItem() is not None)
    record_id = history.activities.currentItem().data(Qt.ItemDataRole.UserRole)
    store = live_backend[2]
    url = "https://example.test/report"
    sources = []
    for index, (title, address, body) in enumerate([
        ("초안", url, "첫 번째 저장 본문"), ("개정", url, "두 번째 저장 본문"),
        ("주소만 연결", "https://example.test/links", None),
    ]):
        when = f"2026-10-21T00:00:0{index}Z"
        sid = store.save_browser_source_record("chrome", address, title, when, record_id)
        if body:
            store.save_browser_content_record(sid, body, when)
        sources.append(sid)
    history.refresh()
    wait_for(app, lambda: len(history.materials.body_targets) == 2 and
             "https://example.test/links" in history.materials.toPlainText())
    assert "URL만 저장됨" in history.materials.toPlainText()
    opened = []
    monkeypatch.setattr("client.material_links.QDesktopServices.openUrl", lambda target: opened.append(target) or True)
    def open_body(links, source_id):
        action = next(url for url, (_, sid, _) in links.body_targets.items() if sid == source_id)
        links.anchorClicked.emit(action)
    open_body(history.materials, sources[0])
    dialog = history.findChild(RecordDetailsDialog)
    wait_for(app, lambda: "첫 번째 저장 본문" in dialog.web.toPlainText())
    assert dialog.tabs.currentWidget() is dialog.web and "두 번째 저장 본문" not in dialog.web.toPlainText()
    dialog.tabs.setCurrentWidget(dialog.materials)
    wait_for(app, lambda: len(dialog.materials.body_targets) == 2)
    open_body(dialog.materials, sources[1])
    wait_for(app, lambda: "두 번째 저장 본문" in dialog.web.toPlainText())
    assert "첫 번째 저장 본문" not in dialog.web.toPlainText() and not opened
    # 선택한 본문을 닫고 최신 본문 탭을 다시 열면 URL만 저장된 최신 자료를 독립적으로 조회한다.
    dialog.tabs.setCurrentWidget(dialog.info)
    dialog.tabs.setCurrentWidget(dialog.web)
    wait_for(app, lambda: "저장된 웹 본문이 없습니다" in dialog.web.toPlainText())
    store.save_browser_content_record(sources[2], "나중에 도착한 본문", "2026-10-21T00:00:03Z")
    dialog.tabs.setCurrentWidget(dialog.info)
    dialog.tabs.setCurrentWidget(dialog.web)
    wait_for(app, lambda: "나중에 도착한 본문" in dialog.web.toPlainText())

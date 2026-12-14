"""일반 실행의 작은 검색 창과 기존 관리 화면 사이의 연결을 검증한다."""

import json
import socket
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtNetwork import QHostAddress, QTcpServer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from client.application_window import ApplicationWindow
from client.compact_search_window import CompactAnswer
from client.window import MainWindow
from shared.activity import ActiveWindow, CurrentActivity
from shared.browser import BrowserPage
from shared.privacy import PrivacySettings, PrivacyState, RecordingStatus
from shared.search_data import DocumentChunk, SourceMetadata

QUERY = "개인정보 저장 기준을 찾아줘"
ACTIVITY = CurrentActivity("collecting", ActiveWindow("가상 앱", "fixture.exe", 42, "가상 창"))


def privacy_state(reason="allowed"):
    """서버가 판정한 상태를 전달하는 고정 응답을 만들며 실제 설정을 변경하지 않는다."""
    return PrivacyState(
        PrivacySettings(reason == "paused", ["blocked.exe"] if reason == "blocked_program" else []),
        RecordingStatus(reason == "allowed", reason),
    )


@pytest.fixture
def status_clients(shell, monkeypatch):
    """기존 신호 전달만 검사하고 건강 확인에 따른 실제 네트워크 시작은 격리한다."""
    management = shell.management
    monkeypatch.setattr(management.activity, "start", lambda: None)
    monkeypatch.setattr(management.privacy.client, "start", lambda: None)
    return management.backend, management.activity, management.privacy.client


@pytest.fixture(scope="module")
def app():
    """모든 화면에 같은 Qt 애플리케이션과 이벤트 루프를 제공한다."""
    instance = QApplication.instance() or QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


@pytest.fixture
def shell(app):
    """기본 실행 셸을 표시하고 테스트 종료 시 네트워크 요청을 함께 정리한다."""
    window = ApplicationWindow()
    window.show()
    window.activateWindow()
    app.processEvents()
    yield window
    window.close()
    app.processEvents()


@pytest.fixture
def delayed_server():
    """종료 전까지 응답을 보류해 실제 Qt 요청의 취소 상태를 확인한다."""
    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            """본문이 없는 가상 응답을 반환하며 Client의 취소를 허용한다."""
            release.wait(timeout=2)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(b"{}")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, *_args):
            """가상 요청도 콘솔에 기록하지 않는다."""
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        assert not thread.is_alive()


def test_normal_start_is_small_and_opens_empty_results_manually(app, shell):
    """일반 실행에서도 검색 전 결과를 열 수 있고 관리 화면이 최소 크기를 키우지 않는다."""
    initial = shell.size()
    assert initial.width() <= 480 and initial.height() <= 150
    assert shell.search.isVisible()
    assert not shell.management.isVisible()
    assert shell.search.query.hasFocus()
    assert shell.search.menu_button.isVisible()
    assert shell.search.result_view_action in shell.search.main_menu.actions()
    assert shell.search.result_view_action.isEnabled()
    assert shell.search.window() is shell
    assert shell.management.window() is shell
    assert not shell.search.search_button.isEnabled()
    shell.search.query.setText("   ")
    assert not shell.search.search_button.isEnabled()
    shell.search.query.setText(QUERY)
    assert shell.search.search_button.isEnabled()
    shell.search.query.clear()

    shell.search.result_view_action.trigger()
    app.processEvents()
    assert shell.search.empty_message.isVisible()
    assert shell.height() > initial.height()
    shell.search.result_view_action.trigger()
    app.processEvents()
    assert shell.size() == initial


def test_history_refreshes_on_show_and_activation_without_losing_selection(app, shell, monkeypatch):
    """다시 열린 전체 목록은 한 번만 갱신하고 뒤쪽 페이지에 있는 선택도 복원한다."""
    history = shell.management.history
    ids = [3, 2, 1]
    requests = []
    stamp = "2026-11-01T03:00:00Z"

    def timeline(path):
        """작은 페이지로 새 기록이 생길 때의 실제 ID 커서 이동을 재현한다."""
        requests.append(path)
        cursor = path.partition("?before=")[2]
        page = [key for key in ids if not cursor or key < int(cursor)]
        rows = [{"id": key, "application": "편집기", "process_name": "editor.exe", "window_title": str(key),
                 "started_at": stamp, "ended_at": stamp, "active_duration_ms": 2000} for key in page[:2]]
        data = {"records": rows, "before": page[1] if len(page) > 2 else None}
        history.list_client.received.emit(json.dumps({"ok": True, "error": None, "data": data}).encode())

    monkeypatch.setattr(history.list_client, "get", timeline)
    monkeypatch.setattr(history.material_client, "get", lambda path: None)
    monkeypatch.setattr(history.original.retry, "post", lambda *args: None)
    history.set_connected(True)
    shell.show_management()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert requests == ["/records/timeline"]
    history.next_button.click()
    history.activities.setCurrentRow(2)
    assert history.activities.currentItem().data(Qt.ItemDataRole.UserRole) == 1

    ids[:0] = [5, 4]
    requests.clear()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert requests == ["/records/timeline", "/records/timeline?before=4", "/records/timeline?before=2"]
    assert history.activities.currentItem().data(Qt.ItemDataRole.UserRole) == 1
    assert history.activities.item(0).data(Qt.ItemDataRole.UserRole) == 5

    for hide, show in ((shell.show_search, shell.show_management),
                       (lambda: shell.management.tabs.setCurrentWidget(shell.management.search),
                        lambda: shell.management.tabs.setCurrentWidget(history))):
        requests.clear()
        hide()
        app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
        app.processEvents()
        assert not requests
        show()
        app.processEvents()
        assert requests.count("/records/timeline") == 1
        assert history.activities.currentItem().data(Qt.ItemDataRole.UserRole) == 1


def test_menu_reuses_management_tabs_and_roundtrip_preserves_search(app, shell):
    """한 단계의 메뉴가 실제 관리 탭을 열고 왕복 뒤 입력·읽기·정렬 상태를 보존한다."""
    search, management = shell.search, shell.management
    actions = shell.management_actions
    expected = {
        management.tabs.indexOf(management.search): "검색",
        management.tabs.indexOf(management.history): "전체 작업 기록",
        management.tabs.indexOf(management.recent): "최근 기록",
        management.tabs.indexOf(management.privacy): "개인정보 설정",
        management.tabs.indexOf(management.current_activity_tab): "현재 작업·연결",
    }
    assert {index: action.text() for index, action in actions.items()} == expected
    assert all(action in search.main_menu.actions() for action in actions.values())
    assert [action.text() for action in actions.values()] == [
        "전체 작업 기록", "최근 기록", "검색", "현재 작업·연결", "개인정보 설정",
    ]
    assert management.search.results.indexOf(management.semantic) == 1
    assert management.tabs.indexOf(management.search) >= 0
    assert management.tabs.indexOf(management.search) in actions
    assert shell.findChildren(MainWindow) == [management]

    chunk = DocumentChunk(
        "fixture-chunk", "7", 0, "가상 출처의 관련 본문",
        SourceMetadata(
            "web", "가상 앱", "chrome.exe", "가상 창",
            "2026-11-08T09:00:00+09:00", "2026-11-08T09:02:00+09:00",
            "2026-11-08T09:01:00+09:00", False,
            browser=BrowserPage("chrome", "가상 자료", "https://example.test/research"),
        ),
    )
    response = CompactAnswer("answer", "가상 요약", "가상 전체 답변", (
        chunk, replace(chunk, id="fixture-second-chunk", context_id=None, chunk_index=1, text="두 번째 가상 본문" * 10),
    ))
    # 화면 상태 보존만 검증하기 위한 명시적 테스트 응답을 주입한다.
    search.search_requested.disconnect()
    search.search_requested.connect(lambda identifier, _query: search.receive_result(identifier, response))
    search.query.setText(QUERY)
    search.submit()
    search.detail_button.click()
    search.evidence_picker.setCurrentIndex(search.evidence_picker.findData(1))
    assert not search.open_record_action.isEnabled() and not search.record_button.isVisible()
    search.evidence_picker.setCurrentIndex(search.evidence_picker.findData(0))
    assert search.open_record_action.isEnabled() and search.record_button.isVisible()
    assert search.body_button.isVisible()
    search.body_button.click()
    assert search.evidence_body.isVisible()
    search.body_button.click()
    assert not search.evidence_body.isVisible()
    search.evidence_content_action.trigger()
    search.evidence_order_actions["longest"].trigger()
    search.source_details_action.trigger()
    previous_size = shell.size()
    previous_detail = search.detail_text.toPlainText()

    for index, action in actions.items():
        action.trigger()
        app.processEvents()
        assert shell.management is management and shell.search is search
        assert management.isVisible() and not search.isVisible()
        assert management.tabs.currentIndex() == index
        assert shell.back_button.isVisible()
        assert shell.findChildren(MainWindow) == [management]
        if index == 0:
            QTest.keyClick(shell.back_button, Qt.Key.Key_Escape)
        else:
            shell.back_button.click()
        app.processEvents()
        assert search.isVisible() and not management.isVisible()
        assert search.query.text() == QUERY
        assert search.detail_panel.isVisible()
        assert search.detail_text.toPlainText() == previous_detail
        assert search.evidence_order_actions["longest"].isChecked()
        assert search.source_details_action.isChecked()
        assert search.source_details.isVisible()
        assert shell.size() == previous_size


def test_normal_query_calls_actual_answer_client_without_example_answer(shell, monkeypatch):
    """일반 제출은 준비 중 고정 응답 대신 실제 답변 Client를 호출한다."""
    received = []
    monkeypatch.setattr(shell.rag, "post", lambda path, payload: received.append((path, payload)))
    search = shell.search
    search.query.setText(QUERY)
    QTest.keyClick(search.query, Qt.Key.Key_Return)
    assert received[0][0] == "/records/answer"
    assert search._pending_id is not None
    assert search.detail_text.toPlainText() == ""
    assert search.evidence_picker.count() == 0
    assert "준비 중" not in search.status.text()


def test_insufficient_question_preserves_long_input_for_body_only(app, shell, monkeypatch):
    """500자까지 허용된 AI 질문을 제목 200자 제한으로 자르거나 제목 URL에 싣지 않는다."""
    search, widget = shell.search, shell.management.search
    widget.set_connected(True)
    widget.process_name.setText("stale.exe")
    widget.period.setCurrentIndex(1)
    widget.source.setCurrentIndex(1)
    calls = []
    monkeypatch.setattr(widget.client, "search", lambda *_: pytest.fail("Unexpected title lookup"))
    monkeypatch.setattr(widget.semantic.client, "search", calls.append)
    monkeypatch.setattr(shell.rag, "post", lambda *_: None)
    assert search.shortcuts.isVisible()
    assert all(k in search.shortcuts.text() for k in ("Enter", "Alt+F"))
    query = "시험" * 246 + "🌾" * 8
    search.query.setText(query)
    search.submit()
    assert search._pending_timer.isActive() and "본문 검색" in search.status.text()
    search.receive_result(search._pending_id, CompactAnswer("insufficient", full_answer="관련 인용 없음"))
    assert not search._pending_timer.isActive()
    assert search.related_button.isVisible() and not search.evidence_button.isVisible()
    search.related_button.click()
    app.processEvents()
    assert widget.results.currentWidget() is widget.semantic
    assert widget.keyword.text() == query
    assert len(calls) == 1 and calls[0].query == query
    assert calls[0].process_name == "" and calls[0].source_type == "all"
    assert calls[0].active_from is calls[0].active_before is None
    widget.button.click()
    assert len(calls) == 2 and calls[-1].query == query
    widget.keyword.setText("짧은 질문")
    assert widget.button.text() == "본문 검색"
    widget.button.click()
    assert len(calls) == 3 and calls[-1].query == "짧은 질문"
    widget.cancel()
    assert "취소" in widget.semantic.status.text()
    shell.back_button.click()
    search.query.clear()
    assert not search.related_button.isVisible() and search.shortcuts.isVisible()


def test_insufficient_with_verified_body_opens_selected_record(shell, monkeypatch):
    """답변을 보류해도 관련 문구와 연결된 작업으로 직접 이동할 수 있다."""
    search = shell.search
    chunk = DocumentChunk(
        "evidence", "48", 0, "일정 변경은 수업 사흘 전까지 가능합니다.",
        SourceMetadata(
            "web", "가상 앱", "chrome.exe", "수업 안내",
            "2026-11-08T09:00:00+09:00", "2026-11-08T09:02:00+09:00",
            "2026-11-08T09:01:00+09:00", False,
            browser=BrowserPage("chrome", "수업 안내", "https://example.test/class"),
        ),
    )
    monkeypatch.setattr(shell.rag, "post", lambda *_: None)
    monkeypatch.setattr("client.record_details.RecordDetailsDialog.open",
                        lambda dialog: opened.append(dialog.record_id))
    opened = []
    search.query.setText(QUERY)
    search.submit()
    search.receive_result(search._pending_id, CompactAnswer("insufficient", evidence=(chunk,)))
    assert search.evidence_button.isVisible() and not search.related_button.isVisible()
    assert search.evidence_button.text() == "검색 후보 보기"
    search.evidence_button.click()
    assert search.detail_heading.text() == "인용 없음"
    assert search.evidence_heading.text() == "검색 후보 1개"
    assert search.source_details.toPlainText().startswith("검색 후보 1\n")
    assert "[1]" not in search.source_summary.text()
    assert not search.answer_section.isVisible() and search.evidence_text.isVisible()
    assert search.evidence_text.toPlainText() == chunk.text
    assert search.record_button.isVisible()
    search.record_button.click()
    assert opened == ["48"]
    QTest.mouseDClick(search.source_summary, Qt.MouseButton.LeftButton)
    assert opened == ["48", "48"]
    search.query.setText("새 검색")
    assert not search.record_button.isVisible()
    search.submit()
    search.search_button.click()
    assert not search._pending_timer.isActive()


def test_connection_popup_shares_last_model_reading_without_new_requests(shell, monkeypatch):
    """팝업은 마지막 확인 결과만 보여주고 설정 화면 진입만으로 AI 설치를 시작하지 않는다."""
    m = shell.management
    monkeypatch.setattr(m.model_client, "check", lambda: pytest.fail("unexpected model request"))
    m.model_status.setText("Ollama 연결됨 · 시험모델 사용 가능")
    shell.search.connection_button.click()
    assert "시험모델 사용 가능" in m.model_summary.text() and m.connection_settings.isVisible()
    m.connection_settings.click()
    assert not m.connection_popup.isVisible() and m.tabs.currentWidget() is m.current_activity_tab
    assert m.model_button.isVisible()


def test_compact_record_lookup_uses_metadata_without_model(shell, monkeypatch):
    """작은 창의 기록 검색은 이전 관리 필터를 제거하고 모델 없이 같은 입력을 전송한다."""
    widget = shell.management.search
    widget.set_connected(True)
    widget.process_name.setText("fixture.exe")
    widget.results.setCurrentWidget(widget.semantic)
    requests = []
    monkeypatch.setattr(widget.client, "search", requests.append)
    monkeypatch.setattr(widget.semantic.client, "search", lambda _: pytest.fail("Unexpected semantic search"))
    monkeypatch.setattr(shell.rag, "post", lambda *_: pytest.fail("Unexpected answer request"))
    shell.search.query.setText(QUERY)
    shell.search.records_button.click()
    assert shell.management.tabs.currentWidget() is widget
    assert widget.results.currentIndex() == 0
    assert len(requests) == 1 and requests[0].keyword == QUERY and not requests[0].process_name


def test_new_program_block_discards_pending_answer(shell, monkeypatch):
    """동일한 상태 반복 조회는 질문을 유지하고 새로 확인한 차단 규칙만 기존 근거를 무효화한다."""
    privacy = shell.management.privacy.client
    monkeypatch.setattr(shell.rag, "post", lambda *_: None)
    privacy.state_received.emit(privacy_state(), "read")
    shell.search.query.setText(QUERY)
    shell.search.submit()
    request_id = shell.search._pending_id
    assert request_id is not None
    privacy.state_received.emit(privacy_state(), "read")
    assert shell.search._pending_id == request_id
    privacy.state_received.emit(privacy_state("blocked_program"), "read")
    assert shell.search._pending_id is None
    assert shell.search.query.text() == QUERY


def test_connection_badge_tracks_health_only(shell, status_clients):
    """작업·보호 수신 오류와 기록 삭제는 마지막 연결 확인 결과를 바꾸지 않는다."""
    backend, activity, privacy = status_clients
    button = shell.search.connection_button
    assert button.text() == "연결 미확인"
    backend.connection_changed.emit(True)
    activity.activity_failed.emit("가상 감지 오류")
    privacy.state_failed.emit("가상 보호 오류")
    assert button.text() == "연결됨"
    privacy.state_received.emit(privacy_state("paused"), "pause")
    assert "일시정지" in shell.management.privacy.summary.text()
    activity.activity_received.emit(CurrentActivity("self_excluded", ACTIVITY.window))
    assert shell.management.window_title.toPlainText() == "가상 창"
    assert "직전 작업" in shell.management.collection_status.text()
    shell.management.history.records_changed.emit()
    assert button.text() == "연결됨"
    backend.connection_changed.emit(False)
    activity.activity_received.emit(ACTIVITY)
    assert button.text() == "연결 확인 실패"


def test_connection_popup_keeps_search_in_place_and_only_checks_on_request(app, shell, monkeypatch):
    """작은 창에서 상태만 펼치고 재확인을 명시할 때만 기존 연결을 조회한다."""
    management = shell.management
    popup = management.connection_popup
    trigger = shell.search.connection_button
    shell.search.query.setText(QUERY)
    initial_geometry = shell.geometry()
    selected = management.tabs.currentWidget()
    clients = (management.backend, management.activity, management.privacy.client)
    calls = []
    for client in clients:
        monkeypatch.setattr(client, "get", lambda path: calls.append(path))
    assert trigger.isVisible() and not popup.isVisible()
    for escape in (False, True):
        QTest.mouseClick(trigger, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert popup.isVisible() and trigger.isChecked()
        assert management.status.isVisible() and management.checked_at.isVisible() and management.button.isVisible()
        assert not management.isVisible() and management.tabs.currentWidget() is selected
        assert shell.geometry() == initial_geometry and shell.search.query.text() == QUERY
        if escape:
            QTest.keyClick(popup, Qt.Key.Key_Escape)
        else:
            QTest.mouseClick(trigger, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert not popup.isVisible() and not trigger.isChecked()
        assert shell.geometry() == initial_geometry
    assert calls == []
    assert shell.findChildren(MainWindow) == [management]
    assert all(not client.timer.isActive() for client in clients)

    management.backend.connection_changed.emit(True)
    management.activity.activity_received.emit(ACTIVITY)
    management.privacy.client.state_received.emit(privacy_state(), "read")
    assert shell.search.connection_button.text() == "연결됨"
    calls.clear()
    started = []
    management.check_started.connect(lambda: started.append(True))
    management.backend.reply = object()
    try:
        management.check()
        assert started == []
    finally:
        management.backend.reply = None
    trigger.click()
    management.button.click()
    assert started == [True] and calls == ["/health"]
    assert shell.search.connection_button.text() == "연결 확인 중"
    assert popup.isVisible() and not management.button.isEnabled()
    management.backend.result.emit("연결됨 — Backend TEST")
    assert management.button.isEnabled() and "TEST" in management.status.text()
    assert "없음" not in management.checked_at.text()
    assert shell.geometry() == initial_geometry


def test_connection_popup_preserves_answer_and_shares_the_last_result(app, shell):
    """연결 상태를 닫아도 펼친 답변은 유지하고 관리 화면에서도 같은 결과를 읽는다."""
    search, management = shell.search, shell.management
    search.search_requested.disconnect()
    answer = CompactAnswer("answer", "요약", "답변 본문")
    search.search_requested.connect(lambda request, _: search.receive_result(request, answer))
    search.query.setText(QUERY)
    search.submit()
    search.detail_button.click()
    app.processEvents()
    previous = shell.geometry()
    search.connection_button.click()
    management.backend.result.emit("서버 연결을 다시 시도해 주세요. " * 5)
    app.processEvents()
    assert management.status.height() >= management.status.heightForWidth(management.status.width())
    assert management.connection_popup.screen().availableGeometry().contains(management.connection_popup.geometry())
    QTest.keyClick(management.button, Qt.Key.Key_Escape)
    assert not management.connection_popup.isVisible()
    assert search.detail_panel.isVisible() and search.detail_text.toPlainText() == "답변 본문"
    assert shell.geometry() == previous
    shell.show_management(management.tabs.indexOf(management.current_activity_tab))
    assert not management.status.isVisible()
    management.connection_toggle.click()
    assert management.status.isVisible() and "다시 시도" in management.status.text()
    shell.show_search()
    assert not management.connection_popup.isVisible() and not management.connection_toggle.isChecked()


def test_management_fits_small_screen_and_keeps_back_button_accessible(app, shell, monkeypatch):
    """작은 작업 영역에서는 관리 본문만 스크롤하고 복귀 버튼과 창은 화면 안에 둔다."""
    bounds = QRect(30, 40, 360, 360)
    screen = SimpleNamespace(availableGeometry=lambda: bounds)
    monkeypatch.setattr(shell, "screen", lambda: screen)

    shell.show_management()
    app.processEvents()

    assert bounds.contains(shell.frameGeometry())
    assert shell.management_scroll.verticalScrollBar().maximum() > 0
    button_bounds = QRect(shell.back_button.mapToGlobal(QPoint()), shell.back_button.size())
    assert shell.back_button.isVisible()
    assert bounds.contains(button_bounds)
    assert shell.management_scroll.widget() is shell.management

    shell.back_button.click()
    app.processEvents()
    assert shell.search.isVisible()
    assert bounds.contains(shell.frameGeometry())


def test_source_information_fits_small_screen_and_keeps_detail_collapse_accessible(
    app, shell, monkeypatch,
):
    """작은 화면에서도 긴 출처 원문을 읽으며 상세 접기 버튼을 화면 안에서 사용할 수 있다."""
    bounds = QRect(30, 40, 360, 360)
    screen = SimpleNamespace(availableGeometry=lambda: bounds)
    monkeypatch.setattr(shell, "screen", lambda: screen)
    monkeypatch.setattr(shell.search, "screen", lambda: screen)
    address = "https://example.test/" + "original-source/" * 60
    chunk = DocumentChunk(
        "small-screen-chunk", "small-screen-record", 0, "화면 안에서 확인할 근거 본문",
        SourceMetadata(
            "web", "가상 앱", "chrome.exe", "길이가 긴 창 제목 " * 30,
            "2026-11-13T09:00:00+09:00", "2026-11-13T09:02:00+09:00",
            "2026-11-13T09:01:00+09:00", False,
            browser=BrowserPage("chrome", "길이가 긴 페이지 제목 " * 30, address),
        ),
    )
    search = shell.search
    response = CompactAnswer("answer", "가상 요약", "가상 답변 [1]\n" * 50, (chunk,))
    search.search_requested.disconnect()
    search.search_requested.connect(lambda identifier, _query: search.receive_result(identifier, response))
    search.query.setText(QUERY)
    search.submit()
    search.detail_button.click()
    search.evidence_content_action.trigger()
    search.source_details_action.trigger()
    app.processEvents()

    assert search.detail_panel.isVisible()
    assert search.source_details.isVisible()
    assert not search.evidence_text.isVisible()
    assert address in search.source_details.toPlainText()
    assert "small-screen-record" in search.source_details.toPlainText()
    assert bounds.contains(shell.frameGeometry())
    collapse_bounds = QRect(search.collapse_button.mapToGlobal(QPoint()), search.collapse_button.size())
    assert search.collapse_button.isVisible() and bounds.contains(collapse_bounds)

    search.collapse_button.click()
    app.processEvents()
    assert search.summary.isVisible()
    assert not search.detail_panel.isVisible()
    assert bounds.contains(shell.frameGeometry())


def test_close_aborts_management_requests_and_stops_polling(app, delayed_server):
    """관리 화면을 숨겨 둔 경우에도 셸 종료는 요청과 반복 조회를 정리한다."""
    window = ApplicationWindow(delayed_server)
    window.show()
    window.show_management()
    management = window.management
    management.check()
    management.activity.start()
    management.privacy.client.start()
    clients = (management.backend, management.activity, management.privacy.client)
    assert all(client.reply is not None for client in clients)

    window.show_search()
    window.close()
    app.processEvents()

    assert all(client.reply is None for client in clients)
    assert all(not client.timer.isActive() for client in clients)
    assert not management.activity.active
    assert not management.privacy.client.active
    assert not management.activity.poll_timer.isActive()
    assert not management.privacy.client.poll_timer.isActive()
    assert not window.isVisible()


def test_close_keeps_pending_answer_and_notifies_without_contents(shell, monkeypatch):
    """트레이로 숨겨도 늦게 온 답을 보존하고 원문 없는 알림에서 같은 창을 복원한다."""
    from PySide6.QtWidgets import QSystemTrayIcon
    messages = []
    monkeypatch.setattr(QSystemTrayIcon, "supportsMessages", lambda: True)
    shell.background = True
    shell.tray = SimpleNamespace(showMessage=lambda *args: messages.append(args))
    monkeypatch.setattr(shell.rag, "post", lambda *args: None)
    shell.search.query.setText("민감할 수 있는 질문")
    shell.search.submit()
    identifier = shell.search._pending_id
    shell.close()
    assert not shell.isVisible() and shell.search._pending_id == identifier
    result = CompactAnswer("answer", "요약", "저장한 답변", ())
    shell.rag.answer_received.emit(identifier + 1, result)
    assert not messages
    shell.rag.answer_received.emit(identifier, result)
    assert messages == [("강써치", "질문 처리가 완료되었습니다.")]
    shell.restore_window()
    assert shell.isVisible() and shell.search._result == result
    assert not (shell.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint)
    shell.background = False
    shell.tray = None


def test_installer_resumes_when_previous_portable_exits(app, tmp_path, monkeypatch):
    """설정 명령을 받지 못하는 구버전의 잠금이 풀리면 재실행 없이 설치를 이어간다."""
    from PySide6.QtCore import QLockFile

    from desktop import launcher

    lock_path = str(tmp_path / "previous-version.lock")
    monkeypatch.setattr(launcher, "_lock_path", lambda port: lock_path)
    previous = QLockFile(lock_path)
    assert previous.tryLock(0)
    window = ApplicationWindow()
    supervisor = launcher.BackendSupervisor(window, 8765, setup_requested=True)
    opened, probes = [], []
    supervisor.setup_activated.connect(lambda: opened.append(True))
    monkeypatch.setattr(supervisor.probe, "get", probes.append)
    try:
        supervisor.start()
        assert supervisor.state == "waiting_previous" and not probes and not opened
        previous.unlock()
        supervisor._resume_install()
        assert supervisor.state == "probing" and probes == ["/health"] and opened == [True]
    finally:
        previous.unlock()
        supervisor.stop()
        window.close()


def test_setup_activation_waits_for_a_complete_frame(app):
    """Qt 소켓에서 분할 전달된 설정 명령을 한 번 처리하고 확인을 보낸다."""
    from desktop.launcher import BackendSupervisor

    window = ApplicationWindow()
    supervisor = BackendSupervisor(window, 8765)
    requests = []
    supervisor.setup_activated.connect(lambda: requests.append(True))
    server = QTcpServer()
    assert server.listen(QHostAddress.SpecialAddress.LocalHost, 0)
    try:
        for suffix in (b"tings\n", b"tup\n"):
            with socket.create_connection(("127.0.0.1", server.serverPort()), timeout=2) as peer:
                assert server.waitForNewConnection(2000)
                supervisor._read_activation(server.nextPendingConnection())
                peer.sendall(b"se")
                QTest.qWait(30)
                assert not requests
                peer.sendall(suffix)
                QTest.qWait(30)
                if suffix == b"tup\n":
                    assert peer.recv(16) == b"opened\n"
        assert requests == [True]
    finally:
        server.close()
        supervisor.stop()
        window.close()


@pytest.mark.parametrize("setup_requested", [False, True])
def test_second_launch_restores_existing_window_without_starting_backend(app, tmp_path, monkeypatch, setup_requested):
    """같은 사용자·포트에 두 번째 창을 열면 소유 창만 복원하고 worker는 생기지 않는다."""
    from desktop import launcher
    monkeypatch.setattr(launcher, "_lock_path", lambda port: str(tmp_path / f"gs-{tmp_path.name}-{port}.lock"))
    first = ApplicationWindow()
    second = ApplicationWindow()
    owner = launcher.BackendSupervisor(first, 8765)
    duplicate = launcher.BackendSupervisor(second, 8765, setup_requested=setup_requested)
    probes, notices, setup_requests = [], [], []
    owner.setup_activated.connect(lambda: setup_requests.append(True))
    monkeypatch.setattr(launcher.QMessageBox, "information", lambda *args: notices.append(args[-1]))
    monkeypatch.setattr(owner.probe, "get", probes.append)
    monkeypatch.setattr(duplicate.probe, "get", lambda _: pytest.fail("duplicate probe"))
    monkeypatch.setattr(launcher.QTimer, "singleShot", lambda *args: None)
    try:
        owner.start()
        duplicate.start()
        QTest.qWait(60)
        if owner.activation.isListening():
            assert first.isVisible() and not notices
            assert setup_requests == ([True] if setup_requested else [])
        elif setup_requested:
            assert duplicate.state == "waiting_previous" and duplicate.upgrade_timer.isActive()
            owner.stop()
            monkeypatch.setattr(duplicate.probe, "get", probes.append)
            duplicate._resume_install()
            assert duplicate.state == "probing" and duplicate.lock.isLocked()
            return
        else:
            # Unix 소켓이 차단된 환경에서는 기존 창 위치를 안내하되 중복 서버는 만들지 않는다.
            assert notices and "이미 실행 중" in notices[0]
        assert not second.isVisible()
        assert probes == ["/health"] and duplicate.process is None
        duplicate.stop()
        assert owner.lock.isLocked()
    finally:
        duplicate.stop()
        owner.stop()
        first.close()
        second.close()

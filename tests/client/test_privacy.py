"""가상 HTTP로 개인정보 UI의 요청·확인·오류를 검사한다. 실제 저장 차단 테스트는 아니다."""

import json
import os
import sys
import threading
import time
from copy import deepcopy
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

if sys.platform != "win32":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMenu

from client.basic_search_source import BasicSource
from client.privacy_client import normalize_processes, read_privacy
from client.window import MainWindow
from shared.browser import BrowserPage, UrlBlockRule
from shared.privacy import PrivacyResponse, PrivacySettings, PrivacyState, RecordingStatus
from shared.protocol import HealthResponse, HealthStatus
from shared.records import ContextRecord
from shared.search import SearchRequest, SearchResults
from shared.search_data import DocumentChunk

GOOD = asdict(PrivacyResponse(PrivacyState(PrivacySettings(False, []),
                                         RecordingStatus(True, "allowed"))))


@pytest.fixture(scope="module")
def app():
    """Qt 이벤트 루프를 테스트 사이에 공유한다."""
    instance = QApplication.instance() or QApplication([])
    instance.setQuitOnLastWindowClosed(False)
    return instance


def wait_for(app, predicate, timeout=4):
    """비동기 응답을 처리하며 조건 완료까지 유한 시간만 기다린다."""
    deadline = time.monotonic() + timeout
    while not predicate():
        app.processEvents()
        if time.monotonic() >= deadline:
            pytest.fail("Privacy UI timed out")
        time.sleep(0.005)
    app.processEvents()


@pytest.fixture
def server():
    """설정 쓰기 적용과 응답 지연을 분리해 서버 성공/Client timeout도 재현한다."""
    settings = {"state": deepcopy(GOOD), "status": 200, "delay": 0, "body": None,
                "put_status": 200, "put_delay": 0, "apply": True, "writes": [], "gets": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            """기록/감지 API는 미구현이고 보호 상태만 가상으로 제공한다."""
            if self.path == "/health":
                self.send_json(asdict(HealthResponse(HealthStatus("test"))), 200, 0)
            elif self.path == "/privacy":
                settings["gets"] += 1
                self.send_json(settings["body"] or settings["state"],
                               settings["status"], settings["delay"])
            elif self.path in settings.get("routes", {}):
                self.send_json({"ok": True, "error": None, "data": settings["routes"][self.path]}, 200, 0)
            else:
                self.send_error(404)

        def do_PUT(self):
            """전송된 필드와 전용 헤더를 기록하고 해당 필드만 가상 설정에 반영한다."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            settings["writes"].append((self.path, body, self.headers.get("X-ContextTrace-Client")))
            if settings["apply"] and settings["put_status"] == 200:
                data = settings["state"]["data"]
                data["settings"].update(body)
                reason = "paused" if data["settings"]["paused"] else "allowed"
                data["recording"] = {"allowed": reason == "allowed", "reason": reason}
            self.send_json(settings["state"], settings["put_status"], settings["put_delay"])

        def send_json(self, body, status, delay):
            """요청 시점 스냅샷을 지연 전송하며 취소된 연결은 정상 정리한다."""
            payload = body if isinstance(body, bytes) else json.dumps(body).encode()
            time.sleep(delay)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            try:
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                return  # 취소/timeout 뒤 닫힌 Client 연결에 쓰는 경우다.

        def log_message(self, *args):
            """설정과 가상 요청을 로그에 남기지 않는다."""
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_port, settings
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


@pytest.fixture
def window(app, server):
    """전체 화면에서 상태 표시와 탭 밖 제어를 검사하고 종료 요청을 정리한다."""
    window = MainWindow(server[0])
    window.privacy.client.poll_timer.setInterval(10000)
    window.show()
    try:
        yield window
    finally:
        window.close()
        app.processEvents()


def connect(app, window):
    """연결 확인과 최초 보호 상태 응답을 기다린다."""
    window.check()
    wait_for(app, lambda: window.privacy.state is not None)
    return window.privacy


def test_url_rules_draft_independent_apply_and_clear(app, window, server):
    """폴링/다른 설정 변경은 초안을 보존하고 URL 전용 요청은 명시적 적용 때만 보낸다."""
    server[1]["state"]["data"]["settings"].update(blocked_urls=[], clipboard_enabled=False)
    privacy = connect(app, window)
    window.tabs.setCurrentWidget(privacy)
    privacy.rule_tabs.setCurrentWidget(privacy.urls)
    urls = privacy.urls
    urls.value.setText(" EXAMPLE.COM ")
    urls.add_button.click()
    assert urls.dirty and not server[1]["writes"]
    urls.value.setText("example.com")
    urls.add_button.click()
    assert len(urls.draft) == 1
    privacy.editor.setPlainText("draft.exe")
    privacy.clipboard_toggle.click()
    wait_for(app, lambda: privacy.state is not None)
    assert urls.dirty and urls.draft == [UrlBlockRule("domain", "example.com")]
    count = server[1]["gets"]
    privacy.client.refresh()
    wait_for(app, lambda: server[1]["gets"] > count and privacy.client.reply is None)
    assert urls.dirty
    urls.value.setText("unfinished.example.com")
    urls.apply_button.click()
    assert "추가" in urls.validation.text() and len(server[1]["writes"]) == 1
    urls.value.clear()
    server[1]["put_delay"] = 0.1
    urls.apply_button.click()
    assert not urls.apply_button.isEnabled() and privacy.state is None
    wait_for(app, lambda: privacy.state is not None)
    assert not urls.dirty and privacy.dirty and privacy.editor.toPlainText() == "draft.exe"
    assert server[1]["writes"][-1] == ("/privacy/blocked-urls", {
        "blocked_urls": [{"kind": "domain", "value": "example.com"}]}, "desktop")
    urls.table.selectRow(0)
    urls.remove_button.click()
    assert urls.dirty
    urls.reset_button.click()
    assert len(urls.draft) == 1 and len(server[1]["writes"]) == 2
    urls.table.selectRow(0)
    urls.remove_button.click()
    urls.apply_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.blocked_urls == [] and not urls.dirty
    assert window.width() == 620


def test_url_unsupported_and_reconnect_preserves_draft(app, window, server):
    """기능 생략 시 다른 제어는 유지하고 재연결 중의 URL 초안은 다시 확인할 때 복원한다."""
    settings = server[1]["state"]["data"]["settings"]
    del settings["blocked_urls"]
    privacy = connect(app, window)
    assert "미지원" in privacy.urls.status.text() and privacy.toggle.isEnabled()
    assert not privacy.urls.add_button.isEnabled()
    settings["blocked_urls"] = []
    privacy.client.refresh()
    wait_for(app, lambda: privacy.urls.add_button.isEnabled())
    privacy.urls.value.setText("example.com")
    privacy.urls.add_button.click()
    window.check()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.urls.dirty and len(privacy.urls.draft) == 1
    privacy.urls.value.setText("https://not-a-domain.example")
    privacy.urls.add_button.click()
    assert privacy.urls.validation.text() and not server[1]["writes"]


@pytest.mark.parametrize("failure", ["echo", "timeout", "http"])
def test_url_write_failure_keeps_draft_and_never_retries(app, window, server, failure):
    """응답 누락/불일치/서버 오류를 적용 성공으로 표시하지 않고 GET으로만 복구한다."""
    server[1]["state"]["data"]["settings"]["blocked_urls"] = []
    privacy = connect(app, window)
    privacy.urls.value.setText("example.com")
    privacy.urls.add_button.click()
    if failure == "echo":
        server[1]["apply"] = False
    elif failure == "timeout":
        server[1]["put_delay"] = 0.2
        privacy.client.timer.setInterval(60)
    else:
        server[1]["put_status"] = 500
    privacy.urls.apply_button.click()
    wait_for(app, lambda: "적용 여부 미확인" in privacy.notice.text())
    assert privacy.urls.dirty and not privacy.urls.apply_button.isEnabled()
    privacy.client.timer.setInterval(3000)
    privacy.refresh_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert len(server[1]["writes"]) == 1
    assert privacy.urls.dirty == (failure != "timeout")


def test_blocked_url_status_requires_configured_rule(app, window, server):
    """차단 성공은 Backend 사유에만 따르며 차단 규칙 없는 모순 응답은 거부한다."""
    data = server[1]["state"]["data"]
    data["settings"]["blocked_urls"] = [{"kind": "domain", "value": "example.com"}]
    data["settings"]["clipboard_enabled"] = True
    data["recording"] = {"allowed": False, "reason": "blocked_url"}
    privacy = connect(app, window)
    assert "차단 URL" in privacy.summary.text()
    assert "미확인 주소" in privacy.summary.text()
    assert "Chrome·Edge 제외" in privacy.clipboard_status.text()
    data["settings"]["blocked_urls"] = []
    privacy.client.refresh()
    wait_for(app, lambda: privacy.state is None)
    assert "호환되지 않는" in privacy.notice.text()


@pytest.mark.parametrize("reason", [
    "allowed", "paused", "blocked_program", "sensitive_content",
    "no_active_window", "unsupported", "error",
])
def test_valid_recording_reasons(reason):
    """저장 허용과 차단 사유를 감지 상태와 별개로 읽는다."""
    body = deepcopy(GOOD)
    body["data"]["settings"] = {"paused": reason == "paused", "blocked_processes": ["sample.exe"]}
    body["data"]["recording"] = {"allowed": reason == "allowed", "reason": reason}
    assert read_privacy(json.dumps(body).encode()).recording.reason == reason


@pytest.mark.parametrize("path,value", [
    (("ok",), 1), (("error",), {}), (("data",), None),
    (("data", "service"), "other"), (("data", "api_version"), True),
    (("data", "settings", "paused"), 0), (("data", "settings", "paused"), True),
    (("data", "settings", "blocked_processes"), "chrome.exe"),
    (("data", "settings", "blocked_processes"), ["CHROME.EXE"]),
    (("data", "settings", "blocked_processes"), ["a.exe", "a.exe"]),
    (("data", "recording", "allowed"), 1), (("data", "recording", "allowed"), False),
    (("data", "recording", "reason"), "unknown"), (("data", "recording", "reason"), []),
])
def test_invalid_or_inconsistent_state(path, value):
    """잘못된 타입·서비스·모순된 상태를 보호 성공으로 표시하지 않는다."""
    body = deepcopy(GOOD)
    target = body
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        read_privacy(json.dumps(body).encode())


@pytest.mark.parametrize("name", ["chrome", "*.exe", "C:\\app.exe", "a/b.exe", ".exe", "a\x00.exe"])
def test_invalid_process_name(name):
    """경로·패턴·제어 문자와 실행 파일명이 아닌 입력을 거부한다."""
    with pytest.raises(ValueError):
        normalize_processes([name])


def test_process_normalization_and_limit():
    """목록 중복/대소문자/빈 목록과 개수 제한을 일관되게 처리한다."""
    assert normalize_processes([" CHROME.EXE ", "chrome.exe", "가상 프로그램.exe"]) == [
        "chrome.exe", "가상 프로그램.exe"]
    assert normalize_processes([]) == []
    with pytest.raises(ValueError):
        normalize_processes([f"a{i}.exe" for i in range(101)])


def test_pause_resume_and_independent_draft(app, window, server):
    """서버 확인 전 상태를 반전하지 않고 일시정지 요청에 입력 중 목록을 섞지 않는다."""
    privacy = connect(app, window)
    assert privacy.toggle.isVisible()  # 현재 작업 탭에서도 일시정지할 수 있다.
    privacy.editor.setPlainText("draft.exe")
    server[1]["put_delay"] = 0.15
    privacy.toggle.click()
    privacy.toggle.click()
    assert privacy.state is None and not privacy.toggle.isEnabled()
    assert "요청 중" in privacy.summary.text()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.paused and privacy.toggle.text() == "기록 재개"
    assert privacy.editor.toPlainText() == "draft.exe" and privacy.dirty
    assert server[1]["writes"] == [("/privacy/paused", {"paused": True}, "desktop")]
    privacy.toggle.click()
    wait_for(app, lambda: privacy.state is not None)
    assert not privacy.state.settings.paused


def test_draft_polling_apply_and_clear(app, window, server):
    """폴링은 초안을 보존하고 목록 적용/전체 해제는 확인된 응답으로만 반영한다."""
    privacy = connect(app, window)
    privacy.editor.setPlainText(" CHROME.EXE \nchrome.exe\n가상.exe")
    count = server[1]["gets"]
    privacy.client.refresh()
    wait_for(app, lambda: server[1]["gets"] > count and privacy.client.reply is None)
    assert privacy.editor.toPlainText().startswith(" CHROME")
    privacy.apply_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.editor.toPlainText() == "chrome.exe\n가상.exe"
    assert not privacy.dirty
    assert server[1]["writes"][0][:2] == (
        "/privacy/blocked-processes", {"blocked_processes": ["chrome.exe", "가상.exe"]})
    privacy.editor.setPlainText("bad/path.exe")
    privacy.apply_button.click()
    assert privacy.validation.text() and len(server[1]["writes"]) == 1
    privacy.reset_button.click()
    assert privacy.editor.toPlainText() == "chrome.exe\n가상.exe"
    privacy.editor.clear()
    privacy.apply_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.blocked_processes == []


@pytest.mark.parametrize("status,body", [(404, None), (500, None), (200, b"bad json")])
def test_read_failure_clears_status_and_recovers(app, window, server, status, body):
    """구형 Backend/전송 오류에서 보호 중이라고 주장하지 않고 초안과 수동 복구를 지원한다."""
    privacy = connect(app, window)
    privacy.editor.setPlainText("draft.exe")
    server[1].update(status=status, body=body)
    privacy.client.refresh()
    wait_for(app, lambda: privacy.state is None)
    assert "미확인" in privacy.summary.text() and not privacy.toggle.isEnabled()
    assert privacy.editor.toPlainText() == "draft.exe"
    server[1].update(status=200, body=None)
    privacy.refresh_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.dirty


def test_write_timeout_does_not_retry_and_reconciles(app, window, server):
    """서버가 적용했어도 응답을 못 받으면 미확인으로 표시하고 GET으로만 복구한다."""
    privacy = connect(app, window)
    privacy.client.timer.setInterval(60)
    server[1]["put_delay"] = 0.2
    privacy.toggle.click()
    wait_for(app, lambda: "적용 여부 미확인" in privacy.notice.text())
    assert privacy.state is None and not privacy.toggle.isEnabled()
    privacy.client.timer.setInterval(3000)
    privacy.refresh_button.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.paused and len(server[1]["writes"]) == 1


def test_write_must_echo_applied_value(app, window, server):
    """정상 HTTP라도 요청한 필드가 반영되지 않았으면 성공으로 처리하지 않는다."""
    privacy = connect(app, window)
    server[1]["apply"] = False
    privacy.toggle.click()
    wait_for(app, lambda: "적용 여부 미확인" in privacy.notice.text())
    assert privacy.state is None and "호환되지 않는" in privacy.notice.text()


def test_recheck_and_close_cancel_late_privacy(app, window, server):
    """이전 연결의 지연 응답과 종료 후 콜백이 보호 상태를 복원하지 못하게 한다."""
    privacy = connect(app, window)
    server[1]["delay"] = 0.2
    count = server[1]["gets"]
    privacy.client.refresh()
    wait_for(app, lambda: server[1]["gets"] > count)
    server[1].update(delay=0, status=404)
    window.check()
    wait_for(app, lambda: "기능 준비 중" in privacy.notice.text())
    assert privacy.state is None
    window.close()
    assert privacy.client.reply is None and not privacy.client.poll_timer.isActive()
    assert not privacy.toggle.isEnabled()


@pytest.mark.parametrize("value", [0, 1, "false", [], {}])
def test_clipboard_setting_rejects_non_boolean(value):
    """클립보드 설정은 명시적 boolean 또는 미지원 null만 허용한다."""
    body = deepcopy(GOOD)
    body["data"]["settings"]["clipboard_enabled"] = value
    with pytest.raises(ValueError):
        read_privacy(json.dumps(body).encode())


def test_legacy_clipboard_unsupported_and_independent_toggle(app, window, server):
    """기존 설정은 유지하고 지원 필드가 있을 때만 클립보드 목표값을 전송한다."""
    del server[1]["state"]["data"]["settings"]["clipboard_enabled"]
    privacy = connect(app, window)
    assert privacy.state.settings.clipboard_enabled is None
    assert "미지원" in privacy.clipboard_status.text()
    assert not privacy.clipboard_toggle.isEnabled() and privacy.toggle.isEnabled()
    data = server[1]["state"]["data"]
    data["settings"].update(clipboard_enabled=False, paused=True)
    data["recording"] = {"allowed": False, "reason": "paused"}
    privacy.client.refresh()
    wait_for(app, lambda: privacy.clipboard_toggle.isEnabled())
    assert "꺼짐" in privacy.clipboard_status.text()
    privacy.editor.setPlainText("draft.exe")
    privacy.clipboard_toggle.click()
    assert privacy.state is None and not privacy.clipboard_toggle.isEnabled()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.clipboard_enabled and privacy.state.settings.paused
    assert privacy.dirty and privacy.editor.toPlainText() == "draft.exe"
    assert server[1]["writes"] == [
        ("/privacy/clipboard", {"clipboard_enabled": True}, "desktop")]
    privacy.clipboard_toggle.click()
    wait_for(app, lambda: privacy.state is not None)
    assert privacy.state.settings.clipboard_enabled is False


def test_clipboard_change_requires_confirmation(app, window, server):
    """설정 PUT이 성공해도 요청한 값이 반영되지 않았으면 켜짐으로 표시하지 않는다."""
    server[1]["state"]["data"]["settings"]["clipboard_enabled"] = False
    server[1]["apply"] = False
    privacy = connect(app, window)
    privacy.clipboard_toggle.click()
    wait_for(app, lambda: "적용 여부 미확인" in privacy.notice.text())
    assert "미확인" in privacy.clipboard_status.text()
    assert not privacy.clipboard_toggle.isEnabled()


def choose_block_url(monkeypatch, window, view, row, choose):
    """우클릭 실제 메뉴에서 URL 명령을 골라 대화창에 전달된 출처로만 선택한다."""
    class PickingMenu(QMenu):
        def exec(self, _pos):
            """실제 QAction의 사용 가능 여부를 확인하고 메뉴의 선택을 돌려준다."""
            action, = [action for action in self.actions() if action.text().startswith("URL 차단")]
            assert action.isEnabled()
            return action

    class Picker:
        @staticmethod
        def getItem(_parent, _title, _label, urls, *_):
            """표시될 URL을 확인하고 테스트에서 지정한 선택을 반환한다."""
            return choose(urls)

    monkeypatch.setattr("client.window.QMenu", PickingMenu)
    monkeypatch.setattr("client.window.QInputDialog", Picker)
    window._record_menu(view, view.visualRect(view.model().index(row, 0)).center())


@pytest.mark.parametrize("source_tab", ["recent", "search", "semantic"])
def test_block_clicked_web_source(app, window, server, monkeypatch, source_tab):
    """세 목록에서 기존 선택과 제목이 같아도 우클릭 행의 실제 URL만 서버 목록에 병합한다."""
    settings = server[1]["state"]["data"]["settings"]
    settings["blocked_urls"] = [{"kind": "domain", "value": "original.test"}]
    privacy = connect(app, window)
    privacy.urls.value.setText("draft.test")
    privacy.urls.add_button.click()
    # 마지막 폴링 뒤 다른 앱에서 저장한 규칙도 우클릭 시 다시 확인한다.
    settings["blocked_urls"].append({"kind": "prefix", "value": "https://other.test/private/"})
    stamp = "2026-05-01T12:00:00+09:00"
    first, second = "https://source.test/one", "https://source.test/two?a=2#x"
    records = [
        ContextRecord(str(i), "Chrome", "chrome.exe", "같은 제목", stamp, stamp, 10, 1,
                      BrowserPage("chrome", "페이지", url)) for i, url in enumerate((first, second), 1)
    ]
    if source_tab == "recent":
        window.tabs.setCurrentWidget(window.recent)
        window.recent.client.close()
        window.recent._show_records(records)
        view = window.recent.table
    elif source_tab == "search":
        window.tabs.setCurrentWidget(window.search)
        window.search._show_results(SearchResults(SearchRequest(), records, False))
        view = window.search.table
    else:
        window.tabs.setCurrentWidget(window.search)
        window.search.results.setCurrentWidget(window.semantic)
        chunks = [
            DocumentChunk("two", None, 0, "가나다", BasicSource("페이지", "웹", second, None, False)),
            DocumentChunk("one", None, 0, "가", BasicSource("페이지", "웹", first, None, False)),
        ]
        window.semantic._show_results(chunks)
        window.semantic.result_order.setCurrentIndex(window.semantic.result_order.findData("shortest"))
        view = window.semantic.table
    view.selectRow(0)

    def choose(urls):
        assert urls == [second]
        return second, True

    choose_block_url(monkeypatch, window, view, 1, choose)
    wait_for(app, lambda: "URL 차단을 적용" in window.block_notice.text())
    expected = [UrlBlockRule("domain", "original.test"), UrlBlockRule("exact", second),
                UrlBlockRule("prefix", "https://other.test/private/")]
    assert server[1]["writes"] == [("/privacy/blocked-urls", {"blocked_urls": [asdict(rule) for rule in expected]}, "desktop")]
    assert privacy.state.settings.blocked_urls == expected
    assert set(privacy.urls.draft) == {*expected, UrlBlockRule("domain", "draft.test")} and privacy.urls.dirty
    privacy.block_url(second)
    wait_for(app, lambda: "이미 차단" in window.block_notice.text())
    assert len(server[1]["writes"]) == 1


def test_history_block_uses_matching_materials_and_explicit_choice(app, window, server, monkeypatch):
    """선택한 작업에 연결된 URL만 제시하고 취소·선택 변경·다른 작업의 자료는 적용하지 않는다."""
    server[1]["state"]["data"]["settings"]["blocked_urls"] = []
    stamp = "2026-05-01T12:00:00+09:00"
    urls = ["https://one.test/post", "https://two.test/page"]
    rows = [{"id": key, "application": "Chrome", "window_title": "https://title.test/",
             "started_at": stamp, "last_active_at": stamp, "active_duration_ms": 1, "process_name": "chrome.exe"}
            for key in (12, 11)]
    routes = server[1]["routes"] = {
        "/records/timeline": {"records": rows, "before": None},
        "/records/12/materials": {"documents": [], "web_pages": [
            {"context_id": 12, "page_title": "자료", "url": url} for url in [*urls, urls[0]]
        ]},
        "/records/11/materials": {"documents": [], "web_pages": [
            {"context_id": 12, "page_title": "다른 작업", "url": urls[0]}
        ]},
    }
    connect(app, window)
    history = window.history
    view = history.activities
    wait_for(app, lambda: history.material_record_id == 12)

    def cancel(choices):
        assert choices == urls
        return "", False

    choose_block_url(monkeypatch, window, view, 0, cancel)

    def switch_record(choices):
        assert choices == urls
        view.setCurrentRow(1)
        return choices[0], True

    choose_block_url(monkeypatch, window, view, 0, switch_record)
    wait_for(app, lambda: history.material_client.reply is None)
    assert not history.material_urls and history.material_record_id is None and not server[1]["writes"]
    routes["/records/11/materials"] = {"documents": [], "web_pages": []}
    view.setCurrentRow(0)
    wait_for(app, lambda: history.material_record_id == 12)
    choose_block_url(monkeypatch, window, view, 0, lambda choices: (choices[1], True))
    wait_for(app, lambda: "URL 차단을 적용" in window.block_notice.text())
    assert server[1]["writes"][0][1] == {"blocked_urls": [{"kind": "exact", "value": urls[1]}]}


def test_context_block_rejects_unsupported_limit_and_unconfirmed_write(app, window, server):
    """기능 미지원·규칙 포화는 저장하지 않고 쓰기 결과가 요청과 다르면 성공으로 표시하지 않는다."""
    settings = server[1]["state"]["data"]["settings"]
    settings["blocked_urls"] = None
    privacy = connect(app, window)
    url = "https://source.test/page"
    privacy.block_url(url)
    assert "지원" in window.block_notice.text() and not server[1]["writes"]
    settings["blocked_urls"] = [{"kind": "domain", "value": f"{i:03}.test"} for i in range(100)]
    privacy.client.refresh()
    wait_for(app, lambda: privacy.urls.editable)
    privacy.block_url(url)
    wait_for(app, lambda: "최대" in window.block_notice.text())
    assert not server[1]["writes"]
    settings["blocked_urls"] = []
    server[1]["apply"] = False
    privacy.block_url(url)
    wait_for(app, lambda: "미확인" in window.block_notice.text())
    assert len(server[1]["writes"]) == 1 and privacy.state is None and privacy.pending_url is None

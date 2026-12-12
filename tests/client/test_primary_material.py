"""첫 연결 자료가 실제 화면의 첫 항목이며, 상세 목록에서 중복되지 않는지 검증한다."""

import json

import pytest
from PySide6.QtWidgets import QApplication

from client.history_widget import HistoryWidget
from client.recent_records import RecentRecordsWidget
from client.record_details import RecordDetailsDialog
from client.records_client import read_recent_records
from shared.protocol import API_VERSION, SERVICE_NAME


def payload(data):
    """클라이언트가 HTTP로 받는 성공 응답과 같은 바이트를 만든다."""
    return json.dumps({"ok": True, "data": data, "error": None}).encode()


def test_history_warns_about_pending_deletion_and_retries_only_copies(monkeypatch):
    """전체 기록이 비어도 대기 중인 사본을 표시하고 새 활동 삭제 없이 재시도한다."""
    app = QApplication.instance() or QApplication([])
    widget = HistoryWidget(8765)
    calls = []
    monkeypatch.setattr(widget.cleanup_client, "post", lambda path, data: calls.append((path, data)))
    widget.set_connected(True)
    try:
        widget._page_received(payload({"records": [], "before": None, "pending_copy_count": 2}))
        assert not widget.cleanup_button.isHidden() and "2개" in widget.cleanup_button.text()
        widget.cleanup_button.click()
        assert calls == [("/records/retry-copy-cleanup", b"{}")]
        widget._cleanup_received(payload({"retried": True, "pending_copy_count": 1}))
        assert widget.cleanup_button.isEnabled() and "1개" in widget.cleanup_button.text()
        widget._cleanup_received(payload({"retried": True}))
        assert widget.cleanup_button.isHidden()
    finally:
        widget.set_connected(False)
        widget.close()
        app.processEvents()


def test_file_label_and_refresh_failure_are_separate_from_saved_body(monkeypatch):
    """경로, 본문, 갱신 실패를 구분하고 좁은 최근 기록 표에서도 실제 파일명을 먼저 읽는다."""
    app = QApplication.instance() or QApplication([])
    recent = RecentRecordsWidget(8765)
    detail = RecordDetailsDialog(8765, 12, "선택 문서", recent)
    try:
        delegate = recent.table.itemDelegateForColumn(4)
        path = r"C:\긴 경로\촬영팀 문서\현장공지.docx"
        assert delegate.displayText(path, recent.locale()) == "현장공지.docx"
        assert delegate.displayText("https://news.example.test/notice", recent.locale()) == "news.example.test/notice"
        data = {"original_file_path": path, "documents": [], "web_pages": []}
        detail._materials_received(payload(data))
        assert "경로만 저장됨" in detail.materials.toPlainText()
        detail._materials_received(payload(data | {
            "document_refresh_failed": True, "document_last_success_at": "2026-12-12T10:00:00Z",
        }))
        text = detail.materials.toPlainText()
        assert "본문 갱신 실패" in text and "마지막 성공" in text and "본문 저장됨" not in text
        calls = []
        monkeypatch.setattr(detail.original, "choose", lambda *args: calls.append(args))
        action = detail.materials.retry_target
        assert action is not None and "원본 다시 읽기" in text
        detail.materials.anchorClicked.emit(action)
        detail._materials_received(payload(data))
        detail.materials.anchorClicked.emit(action)
        assert calls == [(12, path)]
    finally:
        detail.close()
        recent.close()
        app.processEvents()


@pytest.mark.parametrize("kind", ["file", "web"])
def test_primary_is_visible_in_both_lists_and_appears_once_in_dialog(kind):
    """파일과 URL이 함께 있는 작업도 서버가 지정한 자료를 1번에 한 번만 표시한다."""
    app = QApplication.instance() or QApplication([])
    when = "2026-12-08T08:00:00Z"
    file = r"C:\자료\보고서.pdf"
    url = "https://example.test/report"
    first, second = (file, url) if kind == "file" else (url, file)
    primary = {"kind": kind, "value": first}
    process = "viewer.exe" if kind == "file" else "chrome.exe"
    page = {"browser": "chrome", "page_title": "보고서 안내", "url": url}
    row = {"id": "4", "application": process, "process_name": process, "window_title": "열람 기록",
           "started_at": when, "last_active_at": when, "active_duration_ms": 2000, "foreground_count": 1,
           "original_file_path": file, "browser": page, "document": {"file_path": file, "file_type": "pdf"},
           "primary_material": primary}
    recent = RecentRecordsWidget(8765)
    history = HistoryWidget(8765)
    detail = RecordDetailsDialog(8765, 4, "열람 기록", history, original_path=file)
    try:
        recent._show_records(read_recent_records(payload({
            "api_version": API_VERSION, "service": SERVICE_NAME, "records": [row],
        })))
        cell = recent.table.item(0, 4)
        assert recent.table.horizontalHeaderItem(4).text() == "연결 자료 1"
        assert cell.text() == first and cell.toolTip() == first
        history._page_received(payload({"records": [row | {"id": 4}], "before": None}))
        label = history.activities.item(0).text()
        assert "연결 자료 1" in label and first in label

        materials = payload({
            "primary_material": primary,
            "documents": [{"context_id": 4, "id": 3, "file_name": "보고서.pdf", "file_path": file,
                           "original_file_path": file, "captured_at": when}],
            "web_pages": [page | {"context_id": 4, "id": 2, "captured_at": when, "has_content": False}],
        })
        history._materials_received(materials)
        detail._materials_received(materials)
        for view in (history.materials, detail.materials):
            text = view.toPlainText()
            assert "연결 자료 1" in text
            assert text.count(first) == 1
            assert text.index(first) < text.index(second)
    finally:
        detail.close()
        recent.close()
        history.close()
        app.processEvents()

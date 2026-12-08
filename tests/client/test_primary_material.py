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

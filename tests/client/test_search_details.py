"""제목·본문 검색 결과의 더블클릭과 작업 상세 연결을 실제 Qt 입력으로 검증한다."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPlainTextEdit

from client.json_request import JsonRequest
from client.record_details import RecordDetailsDialog
from client.search_widget import SearchWidget
from shared.browser import BrowserPage
from shared.records import ContextRecord
from shared.search import SearchRequest, SearchResults
from shared.search_data import DocumentChunk, SourceMetadata

WHEN = "2026-11-06T09:03:00+09:00"
PAGE = BrowserPage("chrome", "가상 촬영 안내", "https://example.com/camera")
RECORD = ContextRecord("42", "가상 앱", "chrome.exe", "촬영 창", WHEN, WHEN, 0, 1, PAGE)
SOURCE = SourceMetadata("web", "가상 앱", "chrome.exe", "촬영 창", WHEN, WHEN, WHEN, False,
                        browser=PAGE)
CHUNK = DocumentChunk("777", "42", 3, "가상 촬영 안내의 긴 본문", SOURCE)


@pytest.fixture
def search(monkeypatch, tab_settings):
    """탭 설정을 격리하고 개인 기록에 접근하지 않도록 실제 요청 대신 경로만 수집한다."""
    app = QApplication.instance() or QApplication([])
    paths = []
    monkeypatch.setattr(JsonRequest, "_request", lambda self, path, *a, **kw: paths.append(path))
    widget = SearchWidget(12345)
    widget.resize(800, 720)
    widget.set_connected(True)
    widget.show()
    app.processEvents()
    try:
        yield widget, paths
    finally:
        # 중간 검증에서 실패해도 열린 상세 창과 대기 요청을 정리한다.
        widget.set_connected(False)
        widget.close()
        widget.deleteLater()
        app.processEvents()


def double_click(table, row, column):
    """먼저 한 번 눌러 선택한 뒤 같은 셀의 더블클릭 이벤트를 전달한다."""
    QApplication.processEvents()
    pos = table.visualItemRect(table.item(row, column)).center()
    assert table.viewport().rect().contains(pos)
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert table.currentRow() == row
    assert not table.window().findChildren(QDialog)
    clicks = []
    table.cellDoubleClicked.connect(lambda r, c: clicks.append((r, c)))
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QApplication.processEvents()
    assert clicks == [(row, column)]


def test_title_double_click_preserves_selection_on_close(search):
    """처음 자동 선택된 행 대신 실제 클릭한 작업을 열고 닫은 뒤에도 선택을 보존한다."""
    widget, paths = search
    rows = [replace(RECORD, id="11"), RECORD]
    widget.client.results_received.emit(SearchResults(SearchRequest(), rows, False))
    double_click(widget.table, 1, 1)
    dialog, = widget.findChildren(RecordDetailsDialog)
    assert dialog.isVisible() and dialog.record_id == "42"
    assert PAGE.url in dialog.info.toPlainText()
    assert paths == ["/records/42/materials"]
    dialog.close()
    QApplication.processEvents()
    assert widget.table.currentRow() == 1
    assert widget.table.rowCount() == 2 and PAGE.url in widget.detail.toPlainText()


@pytest.mark.parametrize("connected", [False, True])
def test_sorted_body_double_click_opens_context_and_invalidates(search, connected):
    """재정렬 전의 순위로 작업을 찾고, 연결 또는 개인정보 규칙을 재확인하면 상세도 닫는다."""
    widget, paths = search
    body = widget.semantic
    widget.results.setCurrentWidget(body)
    other = replace(CHUNK, id="888", context_id="11", text="짧음")
    body.client.results_received.emit([other, CHUNK])
    body.result_order.setCurrentIndex(body.result_order.findData("longest"))
    assert body.table.item(0, 0).text() == "2"
    double_click(body.table, 0, 3)
    dialog, = widget.findChildren(RecordDetailsDialog)
    assert dialog.isVisible() and dialog.record_id == "42"
    assert PAGE.url in dialog.info.toPlainText()
    assert paths == ["/records/42/materials"]
    widget.set_connected(connected)
    QApplication.processEvents()
    assert not any(dialog.isVisible() for dialog in widget.findChildren(QDialog))
    assert not body.table.rowCount() and not body.detail.toPlainText()


@pytest.mark.parametrize("tab,identifier", [
    ("title", "web-42"), ("title", "0"), ("title", str(2**63)),
    ("body", None), ("body", "web-42"), ("body", "０４２"),
])
def test_unlinked_source_never_requests_record_details(search, tab, identifier):
    """작업 ID가 없으면 별도 요청 없이 선택한 출처만 읽기 전용으로 보여준다."""
    widget, paths = search
    if tab == "title":
        record = replace(RECORD, id=identifier)
        widget.client.results_received.emit(SearchResults(SearchRequest(), [record], False))
        double_click(widget.table, 0, 0)
        selected = widget.detail.toPlainText()
    else:
        widget.results.setCurrentWidget(widget.semantic)
        widget.semantic.client.results_received.emit([replace(CHUNK, context_id=identifier)])
        double_click(widget.semantic.table, 0, 1)
        selected = widget.semantic.detail.toPlainText()
    assert not widget.findChildren(RecordDetailsDialog)
    dialog, = widget.findChildren(QDialog)
    info = dialog.findChild(QPlainTextEdit)
    assert dialog.isVisible() and info.isReadOnly()
    assert PAGE.url in selected and info.toPlainText() == selected
    widget.set_connected(False)
    QApplication.processEvents()
    assert not any(popup.isVisible() for popup in widget.findChildren(QDialog))
    assert not paths

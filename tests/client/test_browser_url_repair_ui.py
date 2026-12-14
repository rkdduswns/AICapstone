"""작업 기록의 과거 기사 주소 복구를 합성 자료로 확인한다."""

import json

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from client.history_widget import HistoryWidget
from client.material_links import MaterialLinks
from client.record_details import RecordDetailsDialog

VIEWER = "https://www.gameple.co.kr/news/articleView.html"
ARTICLE = VIEWER + "?idxno=13579"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def source(**changes):
    return {"id": 9, "context_id": 7, "url": VIEWER, "browser": "chrome",
            "page_title": "테스트 기사", "captured_at": "2026-01-01T10:00:00Z",
            "has_content": False, **changes}


def test_restore_from_history_and_details_keeps_owner_and_checks_reply(app, monkeypatch):
    history = HistoryWidget(18765)
    dialog = RecordDetailsDialog(18765, "7", "작업 요약", history)
    supplied = ARTICLE + "&utm_source=sample#top"
    monkeypatch.setattr("client.material_links.QInputDialog.getText", lambda *args: (supplied, True))
    for links in (history.materials, dialog.materials):
        assert links.repair_client.port == 18765
        calls, changed = [], []
        monkeypatch.setattr(links.repair_client, "put", lambda path, body: calls.append((path, json.loads(body))))
        links.url_restored.connect(lambda: changed.append(True))
        links.show_materials("7", None, web_pages=[source(), source(id=10, url=ARTICLE)])
        assert links.toPlainText().count("기사 주소 복구") == 1
        action, = links.repair_targets
        links.anchorClicked.emit(action)
        assert calls == [("/records/7/browser-url", {"expected_url": VIEWER, "source_id": 9, "corrected_url": supplied})]
        links.repair_client.received.emit(json.dumps({
            "ok": True, "error": None, "data": {"record_id": "7", "source_id": 9, "url": ARTICLE},
        }).encode())
        assert changed == [True] and links.pending_repair is None


@pytest.mark.parametrize("changes", [
    {"url": ARTICLE}, {"url": VIEWER+"?unused=1"}, {"url": VIEWER+"#location"},
    {"url": VIEWER.replace("www.gameple.co.kr", "example.test")}, {"has_content": True},
    {"has_content": None}, {"id": False}, {"id": 0},
])
def test_only_known_empty_url_only_sources_offer_repair(app, changes):
    links = MaterialLinks()
    links.show_materials("7", None, web_pages=[source(**changes)])
    assert not links.repair_targets and "기사 주소 복구" not in links.toPlainText()


def test_invalid_address_and_nested_dialog_owner_change_never_write(app, monkeypatch):
    links = MaterialLinks()
    calls, warnings = [], []
    monkeypatch.setattr(links.repair_client, "put", lambda *args: calls.append(args))
    monkeypatch.setattr("client.material_links.QMessageBox.warning", lambda *args: warnings.append(args[-1]))
    links.show_materials("7", None, web_pages=[source()])
    action, = links.repair_targets
    monkeypatch.setattr("client.material_links.QInputDialog.getText", lambda *args: ("https://example.test/", True))
    links.anchorClicked.emit(action)
    assert warnings and not calls

    def change_selection(*args):
        links.show_materials("8", None, web_pages=[source(context_id=8, id=11)])
        return ARTICLE, True

    monkeypatch.setattr("client.material_links.QInputDialog.getText", change_selection)
    links.anchorClicked.emit(action)
    links.anchorClicked.emit(QUrl("gangsearch://repair-article/7/9"))
    assert not calls and links.pending_repair is None and len(warnings) == 1


def test_conflict_or_wrong_source_never_reports_success(app, monkeypatch):
    links = MaterialLinks()
    restored, warnings = [], []
    links.url_restored.connect(lambda: restored.append(True))
    monkeypatch.setattr(links.repair_client, "put", lambda *args: None)
    monkeypatch.setattr("client.material_links.QInputDialog.getText", lambda *args: (ARTICLE, True))
    monkeypatch.setattr("client.material_links.QMessageBox.warning", lambda *args: warnings.append(args[-1]))
    links.show_materials(7, None, web_pages=[source()])
    action, = links.repair_targets
    links.anchorClicked.emit(action)
    links.repair_client.failed.emit("http", 409)
    assert "변경" in warnings[-1]
    links.anchorClicked.emit(action)
    links.repair_client.received.emit(json.dumps({
        "ok": True, "error": None, "data": {"record_id": "8", "source_id": 9, "url": ARTICLE},
    }).encode())
    assert len(warnings) == 2 and not restored
    links.anchorClicked.emit(action)
    links.cancel_url_repair()
    links.repair_client.failed.emit("http", 403)
    assert len(warnings) == 2 and not restored

"""선택한 작업의 연결 자료만 명시적인 클릭으로 열 수 있는지 확인한다."""

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication

from client.material_links import MaterialLinks, local_material
from client.recent_records import RecentRecordsWidget
from shared.browser import BrowserPage
from shared.records import ContextRecord


@pytest.fixture(scope="module")
def app():
    """Qt 위젯의 선택·열기 동작을 같은 이벤트 루프에서 확인한다."""
    return QApplication.instance() or QApplication([])


@pytest.mark.parametrize("path", [
    "report.pdf", "file:///C:/report.pdf", r"\\server\share\report.pdf",
    r"\\?\C:\report.pdf", r"C:\old\..\report.pdf", r"C:\file.pdf:stream",
    r"C:\NUL\report.pdf",
])
def test_unverified_path_is_text_only(path):
    """URL·상대 경로·공유 경로·장치 이름은 로컬 파일로 취급하지 않는다."""
    assert local_material(path) is None


def test_materials_open_only_attached_targets(app, monkeypatch):
    """가짜 제목은 텍스트로 유지하고 실제 경로와 URL도 클릭 전에는 열지 않는다."""
    material = MaterialLinks()
    opened = []
    monkeypatch.setattr("client.material_links.QDesktopServices.openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr("client.material_links.QFileInfo.isFile", lambda self: True)
    url = "https://example.test/link?x=1&y=2"
    original = r"C:\sample\notes.txt"
    other = r"C:\sample\run.exe"
    pages = [dict(context_id=4, page_title='<a href="file:///C:/bad.exe">제목</a>', url=url)]
    docs = [dict(context_id=4, file_name="run.exe", original_file_path=other, file_path="copy")]
    pages.append(dict(context_id=4, page_title="옛 주소", url="file:///C:/bad.exe"))
    assert material.show_materials(4, original, docs, pages) == (url,)
    assert "열 수 없는 주소" in material.toPlainText()
    assert opened == []
    assert "폴더 열기" in material.toPlainText()
    for href in ("file:///C:/sample/notes.txt", "file:///C:/sample/run.exe", url, "file:///C:/bad.exe"):
        material.anchorClicked.emit(QUrl(href))
    assert opened == [QUrl("file:///C:/sample/notes.txt"), QUrl("file:///C:/sample"), QUrl(url)]
    material.show_materials(5, None)
    material.anchorClicked.emit(QUrl(url))
    assert len(opened) == 3
    with pytest.raises(ValueError):
        material.show_materials(5, None, docs, pages)
    assert not material.targets
    material.close()


def test_incomplete_web_links_show_one_warning_and_keep_body_actions(app):
    """축약한 주소에는 원문 열기 한계를 안내하고 저장 본문 링크를 그대로 둔다."""
    material = MaterialLinks()
    page = dict(context_id=4, page_title="자료", url="https://example.test/watch",
                id=1, browser="chrome", has_content=True)
    material.show_materials(4, None, web_pages=[page])
    assert "다른 페이지" not in material.toPlainText()
    page["url_reduced"] = True
    material.show_materials(4, None, web_pages=[page, {**page, "id": 2}])
    assert material.toPlainText().count("다른 페이지") == 1
    assert material.toPlainText().count("저장 본문 보기") == 2
    material.close()


def test_recent_source_actions_follow_selection(app, monkeypatch):
    """선택한 작업에 해당하는 파일·URL 버튼만 활성화하고 행 교체 후에는 이전 자료를 열지 않는다."""
    widget = RecentRecordsWidget(8765)
    monkeypatch.setattr(widget.web_content, "load_if_needed", lambda: None)
    opened = []
    monkeypatch.setattr("client.material_links.QDesktopServices.openUrl", lambda url: opened.append(url) or True)
    monkeypatch.setattr("client.material_links.QFileInfo.isFile", lambda self: True)
    widget.show()
    widget.connected = True
    stamp = "2026-12-08T08:12:00Z"
    url = "https://example.test/view"
    records = [
        ContextRecord("linked", "Viewer", "viewer.exe", "제목", stamp, stamp, 0, 1,
                      BrowserPage("edge", "웹페이지", url), original_file_path=r"C:\sample\notes.pdf"),
        ContextRecord("plain", "Other", "other.exe", url, stamp, stamp, 0, 1),
    ]
    widget._show_records(records)
    assert opened == []
    widget.open_file_button.click()
    widget.open_url_button.click()
    assert opened == [QUrl("file:///C:/sample/notes.pdf"), QUrl(url)]
    widget.table.selectRow(1)
    assert not widget.open_file_button.isEnabled() and not widget.open_url_button.isEnabled()
    widget.open_url_button.click()
    assert len(opened) == 2
    widget.close()

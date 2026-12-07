"""목록에서 연 작업 하나의 정보와 저장된 자료를 독립된 창에 표시한다."""

import json
from html import escape
from urllib.parse import quote

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import (
    QDialog,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
)

from client.clipboard_widget import ClipboardWidget
from client.document_content_client import DocumentContentClient
from client.json_request import JsonRequest
from client.time_values import format_timestamp
from client.web_content_client import WebContentClient
from client.window_geometry import fit_window
from shared.browser_values import normalize_http_url


def data_object(payload):
    """작업 목록·연결 자료 API의 성공 응답을 읽는다."""
    body = json.loads(payload)
    if (not isinstance(body, dict) or body.get("ok") is not True or "error" not in body
            or body["error"] is not None or not isinstance(body.get("data"), dict)):
        raise ValueError("Invalid history response")
    return body["data"]


class RecordDetailsDialog(QDialog):
    """더블클릭한 ID에 고정하고 목록 갱신과 독립적으로 필요한 탭만 조회한다."""

    def __init__(self, port, record_id, summary, parent, *, original_path=None, browser=None, document=None):
        super().__init__(parent)
        self.record_id = str(record_id)
        self.original_path = original_path
        self.browser, self.document = browser, document
        self.setWindowTitle(f"강써치 — 작업 #{self.record_id} 상세")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs)
        self.info = self._text_tab("작업 정보")
        self.info.setPlainText(summary)
        # 서버에서 확인한 웹 출처만 링크로 만들고 파일 경로·제목 등은 텍스트로 유지한다.
        self.materials = QTextBrowser()
        self.materials.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.materials.setOpenLinks(False)
        self.materials.anchorClicked.connect(self._open_url)
        self.tabs.addTab(self.materials, "연결 자료")
        self.web = self._text_tab("최신 웹 본문")
        self.doc = self._text_tab("최신 문서 본문")
        self.clipboard = ClipboardWidget(port, self)
        self.clipboard.set_record(self.record_id)
        self.tabs.addTab(self.clipboard, "복사 텍스트")

        self.material_client = JsonRequest(port, self)
        self.material_client.received.connect(self._materials_received)
        self.material_client.failed.connect(lambda *_: self._failed(self.materials, "연결 자료 조회 실패"))
        self.web_client = WebContentClient(port, self)
        self.web_client.content_received.connect(self._web_received)
        self.web_client.content_failed.connect(lambda message: self._failed(self.web, message))
        self.doc_client = DocumentContentClient(port, self)
        self.doc_client.content_received.connect(self._document_received)
        self.doc_client.content_failed.connect(lambda message: self._failed(self.doc, message))
        self.requested = set()
        self.tabs.currentChanged.connect(self._read_tab)
        self.finished.connect(self._stop_requests)
        fit_window(self, QSize(780, 600))

    def _text_tab(self, title):
        """공백 없는 긴 URL·경로도 창 너비에 맞게 줄바꿈하고 원문 복사를 허용한다."""
        view = QPlainTextEdit(self)
        view.setReadOnly(True)
        view.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.tabs.addTab(view, title)
        return view

    def _read_tab(self, index):
        """작업 목록의 행 번호를 재사용하지 않고 열린 창의 ID로 조회한다."""
        tab = self.tabs.widget(index)
        if tab is self.clipboard:
            self.clipboard.load_if_needed()
            return
        if tab is self.info or tab in self.requested:
            return
        self.requested.add(tab)
        tab.setPlainText("조회 중…")
        if tab is self.materials:
            self.material_client.get(f"/records/{quote(self.record_id, safe='')}/materials")
        elif tab is self.web:
            self.web_client.fetch(self.record_id, self.browser)
        elif tab is self.doc:
            self.doc_client.fetch(self.record_id, self.document)

    def _materials_received(self, payload):
        """서버가 이 작업에 연결한 문서와 웹페이지의 전체 경로와 수집 시각을 표시한다."""
        try:
            data = data_object(payload)
            lines = [escape(f"원본 파일 · {self.original_path}")] if self.original_path else []
            for row in data["documents"]:
                path = row.get("original_file_path") or row["file_path"]
                lines.append(escape(f"문서 · {row['file_name']}\n{path}\n{format_timestamp(row['captured_at'])}"))
            for row in data["web_pages"]:
                browser = {"chrome": "Chrome", "edge": "Edge"}.get(row["browser"], row["browser"])
                body = "저장된 본문 있음" if row["has_content"] else "저장된 본문 없음"
                address = row["url"]
                if not isinstance(address, str):
                    raise ValueError("Invalid source URL")
                try:
                    link = escape(normalize_http_url(address))
                    address_html = f'<a href="{link}">{escape(address)}</a>'
                except ValueError:
                    address_html = escape(address)
                lines.append(escape(f"{browser} · {row['page_title']}") + "\n" + address_html + "\n"
                             + escape(f"{format_timestamp(row['captured_at'])} · {body}"))
        except (ValueError, TypeError, KeyError):
            self._failed(self.materials, "연결 자료 응답을 읽을 수 없습니다.")
            return
        self.materials.setHtml("<br><br>".join(line.replace("\n", "<br>") for line in lines)
                               or "연결된 문서·웹 자료가 없습니다.")

    def _open_url(self, url):
        """저장된 웹 주소를 사용자가 선택한 경우에만 기본 브라우저로 넘긴다."""
        if url.scheme() in ("http", "https") and url.host() and not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "URL 열기", "기본 브라우저에서 주소를 열 수 없습니다.")

    def _web_received(self, result):
        """본문 조회 결과에 포함된 실제 웹 출처를 함께 표시한다."""
        content = result.content
        if content is None:
            self.web.setPlainText("저장된 웹 본문이 없습니다.")
            return
        self._body(self.web, f"{content.page.page_title or '(제목 없음)'}\n{content.page.url}", content)

    def _document_received(self, result):
        """서버가 추출해 보관한 본문을 상세 창 안에서 바로 읽는다."""
        content = result.content
        if content is None:
            self.doc.setPlainText("저장된 문서 본문이 없습니다.")
            return
        self._body(self.doc, content.document.file_path, content)

    def _body(self, view, source, content):
        """서버에서 일부만 제공한 경우를 창 너비에 따른 표시 생략과 구분한다."""
        limited = " · 일부 본문만 제공됨" if content.truncated else ""
        view.setPlainText(f"{source}\n{format_timestamp(content.captured_at)}{limited}\n\n{content.text}")

    def _failed(self, tab, message):
        """실패한 탭은 다음 진입 시 다시 조회할 수 있게 한다."""
        self.requested.discard(tab)
        tab.setPlainText(message)

    def _stop_requests(self):
        """닫거나 연결이 초기화된 창으로 늦은 응답이 전달되지 않게 한다."""
        for client in (self.material_client, self.web_client, self.doc_client, self.clipboard.client):
            client.close()

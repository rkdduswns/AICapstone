"""목록에서 연 작업 하나의 정보와 저장된 자료를 독립된 창에 표시한다."""

import json
from dataclasses import replace
from pathlib import PureWindowsPath
from urllib.parse import quote

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QDialog,
    QPlainTextEdit,
    QVBoxLayout,
)

from client.clipboard_widget import ClipboardWidget
from client.document_content_client import DocumentContentClient
from client.json_request import JsonRequest
from client.material_links import MaterialLinks
from client.ordered_tabs import OrderedTabs
from client.original_file import OriginalFileEditor
from client.records_client import read_primary_material
from client.time_values import format_duration, format_timestamp
from client.web_content_client import WebContentClient
from client.window_geometry import fit_window
from shared.browser_values import normalize_http_url


def record_summary(record):
    """첫 번째 자료를 맨 위에 두고 같은 위치를 반복하지 않으면서 수집 당시 정보도 표시한다."""
    lines, seen = [], set()

    def add_location(kind, value, label):
        key = (kind, PureWindowsPath(value) if kind == "file" else normalize_http_url(value))
        if key not in seen:
            seen.add(key)
            lines.append(f"{label}{value}")

    primary = record.primary_material
    if primary:
        add_location(primary.kind, primary.value, "연결 자료 1 · ")
    if record.original_file_path:
        add_location("file", record.original_file_path, "원본 파일 · ")
    if lines:
        lines.append("")
    lines.extend((
        f"프로그램: {record.application} · 프로세스: {record.process_name}",
        f"시작: {format_timestamp(record.started_at)}",
        f"마지막 활성: {format_timestamp(record.last_active_at)}",
        f"활성 시간: {format_duration(record.active_duration_ms)}",
        f"창 제목: {record.window_title or '(제목 없음)'}",
    ))
    if record.browser:
        page = record.browser
        name = "Google Chrome" if page.browser == "chrome" else "Microsoft Edge"
        lines.extend((f"브라우저: {name}", f"페이지 제목: {page.page_title or '(제목 없음)'}"))
        if page.url:
            add_location("web", page.url, "URL: ")
        else:
            lines.append("URL: 없음 (새 탭·내부 페이지 등)")
    else:
        lines.append("브라우저 출처: 없음 / 서버 미제공")
    if record.document:
        lines.append(f"문서 유형: {record.document.file_type.upper()}")
        add_location("file", record.document.file_path, "본문 추출 당시 경로: ")
    else:
        lines.append("파일 출처: 없음 / 서버 미제공")
    return "\n".join(lines)

def data_object(payload):
    """작업 목록·연결 자료 API의 성공 응답을 읽는다."""
    body = json.loads(payload)
    if (not isinstance(body, dict) or body.get("ok") is not True or "error" not in body
            or body["error"] is not None or not isinstance(body.get("data"), dict)):
        raise ValueError("Invalid history response")
    return body["data"]


class RecordDetailsDialog(QDialog):
    """더블클릭한 ID에 고정하고 목록 갱신과 독립적으로 필요한 탭만 조회한다."""

    materials_changed = Signal()

    @classmethod
    def for_record(cls, port, record, parent):
        """최근 기록과 제목 검색에서 동일한 작업 정보와 최신 연결 상태를 보여준다."""
        def summary(primary, path):
            """목록의 선택이 바뀌어도 이 창을 연 작업의 정보만 갱신한다."""
            return record_summary(replace(record, primary_material=primary, original_file_path=path))

        return cls(port, record.id, summary, parent, original_path=record.original_file_path,
                   browser=record.browser, document=record.document, primary=record.primary_material)

    def __init__(self, port, record_id, summary, parent, *, original_path=None, browser=None, document=None, primary=None):
        super().__init__(parent)
        self.record_id = str(record_id)
        self.original_path = original_path
        self.primary = primary
        self.browser, self.document = browser, document
        self.setWindowTitle(f"강써치 — 작업 #{self.record_id} 상세")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(self)
        self.info = self._text_tab()
        self.set_summary(summary)
        self.materials = MaterialLinks(port=port)
        self.materials.body_requested.connect(self.show_web_source)
        self.materials.url_restored.connect(self._article_restored)
        self.original = OriginalFileEditor(port, self)
        self.materials.retry_requested.connect(self._choose_original)
        self.original.changed.connect(self._original_changed)
        self.original.failed.connect(lambda message: self._failed(self.materials, message))
        if self.primary or self.original_path:
            self.materials.show_materials(self.record_id, self.original_path, primary=self.primary)
        self.web = self._text_tab()
        self.selected_web_source = None
        self.doc = self._text_tab()
        self.clipboard = ClipboardWidget(port, self)
        self.clipboard.set_record(self.record_id)
        self.tabs = OrderedTabs("record", {
            "info": (self.info, "작업 정보"),
            "materials": (self.materials, "연결 자료"),
            "web": (self.web, "최신 웹 본문"),
            "document": (self.doc, "최신 문서 본문"),
            "clipboard": (self.clipboard, "복사 텍스트"),
        })
        layout.addWidget(self.tabs)

        self.material_client = JsonRequest(port, self)
        self.material_client.received.connect(self._materials_received)
        self.material_client.failed.connect(self._materials_failed)
        # 창을 열기 직전에 수집한 작업은 브라우저나 파일 경로가 뒤늦게 연결될 수 있다.
        self.material_timer = QTimer(self)
        self.material_timer.setSingleShot(True)
        self.material_timer.setInterval(2000)
        self.material_timer.timeout.connect(self._fetch_materials)
        self.material_retries = 0
        self.web_client = WebContentClient(port, self)
        self.web_client.content_received.connect(self._web_received)
        self.web_client.content_failed.connect(lambda message: self._failed(self.web, message))
        self.doc_client = DocumentContentClient(port, self)
        self.doc_client.content_received.connect(self._document_received)
        self.doc_client.content_failed.connect(lambda message: self._failed(self.doc, message))
        self.tabs.page_changed.connect(self._read_tab)
        self.finished.connect(self._stop_requests)
        fit_window(self, QSize(780, 600))

    def set_summary(self, summary):
        """목록의 최신 작업 정보와 이 창에서 확인한 경로로 요약을 다시 그린다."""
        self.summary = summary
        text = summary(self.primary, self.original_path) if callable(summary) else summary
        if self.info.toPlainText() != text:
            self.info.setPlainText(text)

    def sync_materials(self, primary, path):
        """새 목록에 다른 연결 상태가 있으면 상세를 즉시 바꾸고 이전 요청을 취소한다."""
        if (self.primary, self.original_path) == (primary, path):
            return
        self.material_client.close()
        self.material_timer.stop()
        self.primary, self.original_path = primary, path
        self.set_summary(self.summary)
        self.materials.show_materials(self.record_id, path, primary=primary)
        self._fetch_materials()

    def showEvent(self, event):
        """기록을 열 때 해당 ID의 최신 연결 상태를 요청한다."""
        super().showEvent(event)
        self._read_tab(self.tabs.currentIndex())

    def _choose_original(self):
        """상세 창을 연 뒤 목록의 선택이 바뀌어도 창에 고정된 작업만 갱신한다."""
        if self.original_path:
            self.original.choose(int(self.record_id), self.original_path)

    def _original_changed(self, record_id, path):
        """갱신 전 문서의 본문과 경로를 버리고 현재 보이는 탭을 다시 확인한다."""
        if str(record_id) != self.record_id:
            return
        self.doc_client.close()
        self.doc.clear()
        self.document = None
        self.sync_materials(None, path)
        self._read_tab(self.tabs.currentIndex())
        self.materials_changed.emit()

    def _article_restored(self):
        self.material_client.close()
        self._fetch_materials()
        self.materials_changed.emit()

    def _fetch_materials(self):
        """열려 있는 정보·자료 탭에서만 조회하며 다른 작업이나 숨겨진 창을 폴링하지 않는다."""
        if self.isVisible() and self.tabs.currentWidget() in (self.info, self.materials):
            self.material_client.get(f"/records/{quote(self.record_id, safe='')}/materials")

    def _text_tab(self):
        """공백 없는 긴 URL·경로도 창 너비에 맞게 줄바꿈하고 원문 복사를 허용한다."""
        view = QPlainTextEdit(self)
        view.setReadOnly(True)
        view.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        return view

    def _read_tab(self, index):
        """작업 목록의 행 번호를 재사용하지 않고 열린 창의 ID로 조회한다."""
        tab = self.tabs.widget(index)
        self.material_timer.stop()
        if tab is self.web:
            source_id, page = self.selected_web_source or (None, self.browser)
            self.web.setPlainText("조회 중…")
            self.web_client.fetch(self.record_id, page, source_id)
            return
        self.web_client.close()
        self.selected_web_source = None
        self.tabs.setTabText(self.tabs.indexOf(self.web), "최신 웹 본문")
        if tab in (self.info, self.materials):
            self.material_retries = 5
            self._fetch_materials()
            return
        if tab is self.clipboard:
            self.clipboard.load_if_needed()
            return
        if tab is self.doc:
            # 같은 경로에서 갱신에 실패했을 수 있으므로 재진입할 때 저장 상태를 확인한다.
            tab.setPlainText("조회 중…")
            self.doc_client.fetch(self.record_id, self.document)

    def show_web_source(self, record_id, source_id, page):
        """선택한 본문은 이 창의 작업 ID와 출처 ID로만 조회하며 외부 사이트를 열지 않는다."""
        if record_id != self.record_id:
            return
        self.selected_web_source = (source_id, page)
        index = self.tabs.indexOf(self.web)
        self.tabs.setTabText(index, "선택한 웹 본문")
        if self.tabs.currentIndex() == index:
            self._read_tab(index)
        else:
            self.tabs.setCurrentIndex(index)

    def _materials_received(self, payload):
        """서버가 이 작업에 연결한 문서와 웹페이지의 전체 경로와 수집 시각을 표시한다."""
        try:
            data = data_object(payload)
            primary = read_primary_material(data["primary_material"]) if "primary_material" in data else self.primary
            path = data.get("original_file_path", self.original_path)
            self.materials.show_materials(
                self.record_id, path, data["documents"], data["web_pages"], primary=primary, detailed=True,
                refresh_failed=data.get("document_refresh_failed") is True,
                last_success=data.get("document_last_success_at"),
            )
        except (ValueError, TypeError, KeyError):
            self._failed(self.materials, "연결 자료 응답을 읽을 수 없습니다.")
            return
        changed = (self.primary, self.original_path) != (primary, path)
        self.primary, self.original_path = primary, path
        self.set_summary(self.summary)
        if changed:
            self.materials_changed.emit()
        waiting_for_body = self.tabs.currentWidget() is self.materials and any(
            row.get("has_content") is False for row in data["web_pages"]
        )
        if ((primary is None or waiting_for_body) and "primary_material" in data and self.material_retries > 0
                and self.isVisible() and self.tabs.currentWidget() in (self.info, self.materials)):
            self.material_retries -= 1
            self.material_timer.start()

    def _materials_failed(self, reason, status):
        """작업 삭제·차단 응답 뒤에는 목록에서 전달받았던 위치도 남기지 않는다."""
        if reason == "http" and status in (403, 404):
            self.primary, self.original_path = None, None
            self.info.setPlainText("작업을 조회할 수 없습니다.")
        self._failed(self.materials, "연결 자료 조회 실패")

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
        tab.setPlainText(message)

    def _stop_requests(self):
        """닫거나 연결이 초기화된 창으로 늦은 응답이 전달되지 않게 한다."""
        self.material_timer.stop()
        self.materials.cancel_url_repair()
        self.original.close()
        for client in (self.material_client, self.web_client, self.doc_client, self.clipboard.client):
            client.close()

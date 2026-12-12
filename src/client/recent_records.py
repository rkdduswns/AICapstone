"""최근 저장 기록 목록과 새로고침 화면. DB를 직접 읽거나 쓰지 않는다."""

from dataclasses import replace
from pathlib import PureWindowsPath

from PySide6.QtCore import QDateTime, QSignalBlocker, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from client.clipboard_widget import ClipboardWidget
from client.document_content_widget import DocumentContentWidget
from client.material_links import file_action, local_material, open_local_material
from client.ordered_tabs import OrderedTabs
from client.original_file import OriginalFileEditor, SourceOptions
from client.pending_browser_link import PendingBrowserLink
from client.record_details import RecordDetailsDialog
from client.records_client import RecordsClient
from client.time_values import format_duration, format_timestamp
from client.web_content_widget import WebContentWidget
from shared.browser_values import normalize_http_url
from shared.records import RECENT_RECORDS_LIMIT, ContextRecord


class MaterialNameDelegate(QStyledItemDelegate):
    """좁은 열에서는 파일명이나 도메인을 먼저 보여 주고 선택·복사·도움말에는 전체 값을 유지한다."""

    def displayText(self, value, locale):
        """주소에서 프로토콜을 덜어 내고 Windows 경로에서 마지막 파일명을 꺼낸다."""
        if isinstance(value, str):
            if value.casefold().startswith(("https://", "http://")):
                return value.split("://", 1)[1]
            if PureWindowsPath(value).is_absolute():
                return PureWindowsPath(value).name or value
        return super().displayText(value, locale)


class RecentRecordsWidget(QWidget):
    """목록은 응답 단위로 교체하고 조회 실패 시 이전 기록을 비운다."""

    def __init__(self, port: int, parent: QWidget | None = None) -> None:
        """독립적인 기록 요청과 읽기 전용 목록/상세 화면을 준비한다."""
        super().__init__(parent)
        self.connected = False
        self.loaded = False
        self.records: list[ContextRecord] = []
        self.restore_record_id = None
        self.original = OriginalFileEditor(port, self)
        self.original.changed.connect(lambda *_: self.refresh())
        self.original.failed.connect(self._attachment_failed)
        # 탭 표시와 앱 활성화가 같은 순간에 발생해도 목록 조회를 한 번만 예약한다.
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(lambda: self.refresh(latest=True))
        QApplication.instance().applicationStateChanged.connect(self._application_state_changed)
        self.client = RecordsClient(port, self)
        self.client.records_received.connect(self._show_records)
        self.client.records_failed.connect(self._show_error)
        self.pending_browser = PendingBrowserLink(port, self)
        self.pending_browser.linked.connect(self._browser_linked)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"최근 {RECENT_RECORDS_LIMIT}건 · 마지막 활성 시각순 · PC 현지 시각"))
        self.status = QLabel("대기 — Backend 연결을 확인해 주세요.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.button = QPushButton("최근 기록 새로고침")
        self.button.setEnabled(False)
        self.button.clicked.connect(self.refresh)
        layout.addWidget(self.button)
        self.manual_button = QPushButton("출처 연결 옵션")
        self.sources = SourceOptions(self.manual_button)
        self.attach_button = self.sources.file
        self.sources.setEnabled(False)
        self.attach_button.setEnabled(False)
        self.attach_button.clicked.connect(self._attach_document)
        layout.addWidget(self.manual_button)
        layout.addWidget(self.sources)
        self.table = QTableWidget(0, 5)
        self.table.setItemDelegateForColumn(4, MaterialNameDelegate(self.table))
        self.table.setHorizontalHeaderLabels(["프로그램", "창 제목", "마지막 활성", "활성 시간", "연결 자료 1"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 125), (2, 150), (3, 80), (4, 140)):
            self.table.setColumnWidth(column, width)
        self.table.itemSelectionChanged.connect(self._show_selection)
        self.table.cellDoubleClicked.connect(self._open_details)
        self.table.setToolTip("기록을 더블클릭하면 전체 정보를 볼 수 있습니다.")
        layout.addWidget(self.table, 1)
        self.selection_label = QLabel("선택한 작업 없음")
        selected = QHBoxLayout()
        selected.addWidget(self.selection_label, 1)
        self.open_file_button = QPushButton("파일 열기")
        self.open_file_button.clicked.connect(self._open_selected_file)
        self.open_url_button = QPushButton("URL 열기")
        self.open_url_button.clicked.connect(self._open_selected_url)
        for button in (self.open_file_button, self.open_url_button):
            button.setEnabled(False)
            selected.addWidget(button)
        layout.addLayout(selected)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setTabChangesFocus(True)
        self.detail.setPlaceholderText("기록을 선택하면 전체 제목과 시간 정보를 확인할 수 있습니다.")
        self.clipboard = ClipboardWidget(port, self)
        self.web_content = WebContentWidget(port, self)
        self.document_content = DocumentContentWidget(port, self)
        self.document_content.retry_requested.connect(self._attach_document)
        self.detail_tabs = OrderedTabs("recent", {
            "info": (self.detail, "작업 정보"),
            "clipboard": (self.clipboard, "복사 텍스트"),
            "web": (self.web_content, "웹 본문"),
            "document": (self.document_content, "문서 본문"),
        })
        self.detail_tabs.setMinimumHeight(220)
        self.detail_tabs.setMaximumHeight(260)
        self.detail_tabs.page_changed.connect(self._detail_tab_changed)
        layout.addWidget(self.detail_tabs)
        self.updated_at = QLabel("마지막 정상 조회: 없음")
        layout.addWidget(self.updated_at)

    def set_connected(self, connected: bool) -> None:
        """연결 재확인 시 요청을 취소하고 그 전 서버에서 받은 기록을 지운다."""
        for dialog in self.findChildren(RecordDetailsDialog):
            dialog.close()
        self.refresh_timer.stop()
        self.original.close()
        self.client.close()
        self.pending_browser.close()
        self.connected = connected
        self.restore_record_id = None
        self.loaded = False
        self._clear_rows()
        self.status.setText("조회 대기 — 최근 기록을 확인해 주세요." if connected
                            else "대기 — Backend 연결을 확인해 주세요.")
        self.button.setEnabled(connected)
        if connected and self.isVisible():
            self.refresh_timer.start(0)

    def showEvent(self, event) -> None:
        """관리 화면을 닫았다가 같은 탭으로 돌아온 경우에도 최신 기록을 읽는다."""
        super().showEvent(event)
        if self.connected:
            self.refresh_timer.start(0)

    def _application_state_changed(self, state) -> None:
        """다른 앱에서 강써치로 돌아올 때 최근 기록을 갱신한다."""
        if self.connected and state == Qt.ApplicationState.ApplicationActive:
            self.refresh_timer.start(0)

    def refresh(self, *, latest: bool = False) -> None:
        """현재 선택을 기억하고 요청 중 버튼을 잠가 중복 클릭을 막는다."""
        if not self.connected:
            return
        if self.client.reply is not None:
            if not latest:
                return
            self.client.close()
        # 응답을 기다리는 동안 선택 강조·상세 정보와 사용자의 새 선택을 유지한다.
        self.pending_browser.close()
        self.loaded = False
        self.status.setText("조회 중 — 최근 작업 기록을 불러오고 있습니다.")
        self.button.setEnabled(False)
        self.client.refresh()

    def refresh_after_rule_change(self) -> None:
        """차단 전 표·본문과 진행 중 조회를 폐기하고 서버가 여전히 제공하는 작업만 복원한다."""
        row = self.table.currentRow()
        if 0 <= row < len(self.records):
            self.restore_record_id = self.records[row].id
        self.refresh_timer.stop()
        self._clear_rows()
        self.refresh(latest=True)

    def _show_records(self, records: list[ContextRecord]) -> None:
        """중복 누적 없이 목록을 교체하고 같은 ID가 있으면 선택을 복원한다."""
        self.loaded = True
        row = self.table.currentRow()
        selected_id = self.records[row].id if 0 <= row < len(self.records) else self.restore_record_id
        self.restore_record_id = None
        with QSignalBlocker(self.table):
            self.records = records
            self.table.setRowCount(len(records))
            selected = 0
            dialogs = self.findChildren(RecordDetailsDialog)
            for row, record in enumerate(records):
                if record.id == selected_id:
                    selected = row
                for dialog in dialogs:
                    if dialog.record_id == record.id:
                        dialog.sync_materials(record.primary_material, record.original_file_path)
                values = (record.application, record.window_title or "(제목 없음)",
                          format_timestamp(record.last_active_at),
                          format_duration(record.active_duration_ms),
                          record.primary_material.value if record.primary_material else "—")
                for column, value in enumerate(values):
                    # 기본 표 항목은 문자열을 HTML로 해석하지 않는다. 원문은 아래 상세란에 보존한다.
                    item = QTableWidgetItem(value)
                    # 긴 경로는 가로 스크롤·툴팁과 작업 상세에서 원문 전체를 확인한다.
                    if column == 4:
                        item.setToolTip(value)
                    self.table.setItem(row, column, item)
            if records:
                self.table.selectRow(selected)
        self.original.selected()
        # 같은 작업도 재수집됐을 수 있으므로 선택 표시는 유지하고 상세 캐시만 비운다.
        self.clipboard.set_record(None)
        self.document_content.set_record(None)
        self.web_content.set_record(None)
        self._show_selection()
        if records and (not records[0].primary_material or records[0].primary_material.kind == "web"):
            self.pending_browser.watch(records[0].id, records[0].process_name)
        self.status.setText(f"최근 기록 {len(records)}건" if records else "저장된 작업 기록이 없습니다.")
        self.updated_at.setText("마지막 정상 조회: "
                               + QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm"))
        self.button.setEnabled(self.connected)

    def _browser_linked(self, record_id, primary, page):
        """표를 새로 만들지 않고 늦게 저장된 URL과 해당 작업의 본문만 보완한다."""
        if not self.records or self.records[0].id != record_id:
            return
        if (self.records[0].primary_material, self.records[0].browser) == (primary, page):
            # URL을 받은 뒤 본문만 채워졌다면 작업 요약의 선택과 스크롤을 건드리지 않는다.
            if self.table.currentRow() == 0:
                self.web_content.load_if_needed()
            return
        self.records[0] = replace(self.records[0], primary_material=primary, browser=page)
        item = self.table.item(0, 4)
        item.setText(primary.value)
        item.setToolTip(primary.value)
        if self.table.currentRow() == 0:
            self._show_selection()

    def _show_selection(self) -> None:
        """선택 기록의 시간과 브라우저/파일 출처를 일반 텍스트로 표시한다.

        페이지 제목과 Windows 창 제목은 다른 출처이므로 구분한다. URL을 HTML 링크로
        해석하거나 자동 실행하지 않아 긴 주소와 태그 모양의 제목도 그대로 확인할 수 있다.
        """
        self.open_file_button.setEnabled(False)
        self.open_url_button.setEnabled(False)
        row = self.table.currentRow()
        if not 0 <= row < len(self.records):
            self.selection_label.setText("선택한 작업 없음")
            self.sources.setEnabled(False)
            self.attach_button.setEnabled(False)
            self.original.selected()
            self.detail.clear()
            self.clipboard.set_record(None)
            self.web_content.set_record(None)
            self.document_content.set_record(None)
            return
        if not self.isVisible():
            return  # 숨겨진 목록의 갱신으로 본문이나 원본 재연결까지 요청하지 않는다.
        record = self.records[row]
        self.selection_label.setText(f"선택한 작업 #{record.id}")
        # 구형 서버의 문자열 ID는 조회에만 쓰고 숫자 작업 전용 파일 API로 보내지 않는다.
        editable = (record.id.isascii() and record.id.isdecimal() and len(record.id) <= 19
                    and 0 < int(record.id) < 2**63)
        self.sources.setEnabled(self.connected)
        self.attach_button.setEnabled(self.connected and editable)
        self.original.selected(int(record.id) if editable else None, record.original_file_path)
        self.clipboard.set_record(record.id)
        self.web_content.set_record(record)
        self.open_url_button.setEnabled(bool(self._selected_url()))
        path = self._selected_file()
        self.open_file_button.setEnabled(path is not None)
        self.open_file_button.setText(file_action(path) if path else "파일 열기")
        self.web_content.load_if_needed()
        self.document_content.set_record(record)
        if self.detail_tabs.currentWidget() is not self.web_content:
            self._detail_tab_changed(self.detail_tabs.currentIndex())
        self.detail.setPlainText(self._summary(record))

    def _selected_file(self):
        """버튼 클릭 시에도 현재 행의 경로를 사용한다."""
        row = self.table.currentRow()
        if self.connected and 0 <= row < len(self.records):
            record = self.records[row]
            primary = record.primary_material
            if primary and primary.kind == "file":
                return local_material(primary.value)
            return local_material(record.original_file_path or (record.document.file_path if record.document else None))
        return None

    def _open_selected_file(self):
        """파일 열기는 사용자 클릭만 처리한다."""
        path = self._selected_file()
        if path:
            open_local_material(self, path)

    def _selected_url(self):
        """첫 번째 자료가 웹 주소이면 최신 수집 페이지보다 그 주소를 먼저 연다."""
        row = self.table.currentRow()
        if self.connected and 0 <= row < len(self.records):
            record = self.records[row]
            primary = record.primary_material
            if primary and primary.kind == "web":
                return primary.value
            return record.browser.url if record.browser else None
        return None

    def _open_selected_url(self):
        """사용자가 클릭한 시점에도 선택한 작업의 실제 주소를 다시 확인한다."""
        address = self._selected_url()
        if address and not QDesktopServices.openUrl(QUrl(normalize_http_url(address))):
            self.status.setText("기본 브라우저에서 주소를 열 수 없습니다.")

    @staticmethod
    def _summary(record):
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

    def _open_details(self, row, _column):
        """더블클릭한 행의 원본 값을 복사해 목록 새로고침과 분리한다."""
        if self.connected and 0 <= row < len(self.records):
            record = self.records[row]
            def summary(primary, path):
                """창을 연 뒤 연결된 자료도 같은 작업의 요약과 목록에 반영한다."""
                return self._summary(replace(record, primary_material=primary, original_file_path=path))

            dialog = RecordDetailsDialog(self.client.port, record.id, summary, self,
                                         original_path=record.original_file_path,
                                         browser=record.browser, document=record.document, primary=record.primary_material)
            dialog.materials_changed.connect(self.refresh)
            dialog.open()

    def _attach_document(self) -> None:
        """선택된 실제 저장 기록을 연결 대상으로 전달하고 파일 내용을 직접 추출하지 않는다."""
        row = self.table.currentRow()
        if self.connected and 0 <= row < len(self.records):
            record = self.records[row]
            self.original.choose(int(record.id), record.original_file_path)

    def _attachment_failed(self, message: str) -> None:
        """같은 원본을 다시 읽다 실패한 경우 이전 본문이 화면에 남지 않게 한다."""
        self.status.setText(message)
        self.document_content.invalidate()

    def _detail_tab_changed(self, index: int) -> None:
        """복사·문서 탭은 열 때 조회하고 웹 본문은 선택 시 시작한 조회를 재사용한다."""
        if self.detail_tabs.widget(index) is self.clipboard:
            self.clipboard.load_if_needed()
        elif self.detail_tabs.widget(index) is self.web_content:
            self.web_content.load_if_needed()
        elif self.detail_tabs.widget(index) is self.document_content:
            self.document_content.load_if_needed()

    def _clear_rows(self) -> None:
        """이전 응답과 선택된 상세 내용이 새 결과에 섞이지 않도록 비운다."""
        self.open_file_button.setEnabled(False)
        self.open_url_button.setEnabled(False)
        self.records = []
        self.selection_label.setText("선택한 작업 없음")
        self.sources.setEnabled(False)
        self.attach_button.setEnabled(False)
        self.table.setRowCount(0)
        self.detail.clear()
        self.clipboard.set_record(None)
        self.web_content.set_record(None)
        self.document_content.set_record(None)

    def _show_error(self, message: str) -> None:
        """빈 목록과 오류를 구분하며 수동 새로고침으로 복구할 수 있게 한다."""
        self._clear_rows()
        self.status.setText(message)
        self.button.setEnabled(self.connected)

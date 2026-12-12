"""개별 작업 기록과 연결 자료를 조회하고 원본 수정·삭제를 제공한다."""

from pathlib import PureWindowsPath

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from client.browser_recovery import BrowserRecoveryButton
from client.json_request import JsonRequest
from client.material_links import MaterialLinks
from client.original_file import OriginalFileEditor, SourceOptions
from client.pending_browser_link import PendingBrowserLink
from client.record_details import RecordDetailsDialog, data_object
from client.records_client import read_primary_material
from client.time_values import format_duration, format_timestamp, parse_timestamp
from shared.activity import ACTIVITY_HISTORY_PATH


class HistoryWidget(QWidget):
    """작업을 저장한 순서로 표시하고 선택한 ID로 연결 자료를 요청한다."""

    records_changed = Signal()
    material_urls_changed = Signal()

    def __init__(self, port, parent=None):
        """목록·상세·삭제 요청을 분리해 선택 전환 시 늦은 응답을 취소한다."""
        super().__init__(parent)
        self.connected = False
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setSingleShot(True)
        self.refresh_timer.timeout.connect(self._refresh_visible)
        QApplication.instance().applicationStateChanged.connect(self._application_state_changed)
        self.refresh_rows = None
        self.before = None
        self.list_client, self.delete_client = JsonRequest(port, self), JsonRequest(port, self)
        self.activity_client = JsonRequest(port, self)
        self.activity_client.received.connect(self._activity_received)
        self.activity_details = {}
        self.list_client.received.connect(self._page_received)
        self.delete_client.received.connect(self._deleted)
        for client in (self.list_client, self.delete_client):
            client.failed.connect(lambda reason, status: self._error("기록 요청에 실패했습니다."))
        layout = QVBoxLayout(self)
        self.status = QLabel("연결 확인 후 작업 기록을 조회할 수 있습니다.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.cleanup_client = JsonRequest(port, self)
        self.cleanup_client.received.connect(self._cleanup_received)
        self.cleanup_client.failed.connect(lambda *_: self._show_pending_copies(None))
        self.cleanup_button = QPushButton()
        self.cleanup_button.hide()
        self.cleanup_button.clicked.connect(self._retry_cleanup)
        layout.addWidget(self.cleanup_button)
        buttons = QHBoxLayout()
        self.original = OriginalFileEditor(port, self)
        self.original.changed.connect(self.original_changed)
        self.original.failed.connect(self._original_failed)
        self.material_client = JsonRequest(port, self)
        self.material_client.received.connect(self._materials_received)
        self.material_client.failed.connect(self._materials_failed)
        self.pending_browser = PendingBrowserLink(port, self)
        self.pending_browser.linked.connect(self._browser_linked)
        self.material_record_id = None
        self.material_urls = ()
        self.displayed_materials = None
        self.options = QPushButton("출처 연결 옵션")
        self.sources = SourceOptions(self.options)
        self.file_button = self.sources.file
        self.file_button.clicked.connect(self._choose_original)
        self.refresh_button = QPushButton("기록 새로고침")
        self.next_button = QPushButton("다음 작업 200건")
        self.delete_button = QPushButton("선택 작업 삭제")
        self.delete_all_button = QPushButton("전체 기록 삭제")
        for button in (self.options, self.refresh_button, self.next_button, self.delete_button, self.delete_all_button):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        layout.addWidget(self.sources)
        self.activities = QListWidget()
        self.activities.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.materials = MaterialLinks(port=port)
        self.materials.body_requested.connect(self._open_web_source)
        self.materials.retry_requested.connect(self._choose_original)
        self.materials.url_restored.connect(self._article_restored)
        self.activities.itemDoubleClicked.connect(self._open_details)
        self.activities.setToolTip("기록을 더블클릭하면 전체 정보를 볼 수 있습니다.")
        self.activities.currentRowChanged.connect(self._show_materials)
        layout.addWidget(self.activities, 2)
        self.selection_label = QLabel("선택한 작업 없음")
        selection = QHBoxLayout()
        selection.addWidget(self.selection_label, 1)
        self.recovery = BrowserRecoveryButton(port, self)
        self.recovery.linked.connect(self.records_changed)
        self.recovery.linked.connect(self.refresh)
        selection.addWidget(self.recovery)
        layout.addLayout(selection)
        layout.addWidget(self.materials, 1)
        self.refresh_button.clicked.connect(self.refresh)
        self.next_button.clicked.connect(self._next_page)
        self.delete_button.clicked.connect(self.delete_selected)
        self.delete_all_button.clicked.connect(self.delete_all)
        self.set_connected(False)

    def set_connected(self, connected):
        """재연결 시 이전 서버의 선택·요청·표시를 비운다."""
        for dialog in self.findChildren(RecordDetailsDialog):
            dialog.close()
        self.materials.cancel_url_repair()
        self.recovery.reset()
        for client in (self.list_client, self.delete_client, self.activity_client):
            client.close()
        self.activity_details.clear()
        self.cleanup_client.close()
        self.cleanup_button.hide()
        self.pending_browser.close()
        self.refresh_timer.stop()
        self.connected, self.before = connected, None
        self.refresh_rows = None
        self.activities.clear()
        self.selection_label.setText("선택한 작업 없음")
        self.materials.clear()
        self.original.close()
        self.material_client.close()
        self.options.setEnabled(connected)
        self.sources.setEnabled(False)
        self.refresh_button.setEnabled(connected)
        self.delete_all_button.setEnabled(connected)
        self.delete_button.setEnabled(False)
        self.next_button.setEnabled(False)
        if connected and self.isVisible():
            self.refresh_timer.start(0)

    def _choose_original(self):
        """과거 페이지에 있는 작업도 실제 ID를 대상으로 수정한다."""
        item = self.activities.currentItem()
        if item:
            self.original.choose(item.data(Qt.ItemDataRole.UserRole), item.data(Qt.ItemDataRole.UserRole + 1))

    def _original_failed(self, message):
        """같은 파일을 다시 골랐다가 실패하면 이전 본문의 상태도 다시 확인한다."""
        self.status.setText(message)
        if self.connected and self.activities.currentItem():
            self._show_materials(self.activities.currentRow(), retry_original=False)

    def original_changed(self, record_id, path):
        """현재 페이지와 선택을 보존하면서 해당 경로·자료만 새로 조회한다."""
        for index in range(self.activities.count()):
            item = self.activities.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == record_id:
                item.setData(Qt.ItemDataRole.UserRole + 1, path)
                row = item.data(Qt.ItemDataRole.UserRole + 2)
                self._display_row(item, row | {"original_file_path": path, "primary_material": None})
                self.refresh()
                break

    def showEvent(self, event):
        """탭 진입과 작은 검색창에서 관리 화면으로 돌아오는 경우 모두 갱신한다."""
        super().showEvent(event)
        if self.connected:
            self.refresh_timer.start(0)

    def _application_state_changed(self, state):
        """다른 앱에서 전체 기록 화면으로 돌아오면 최신 작업을 다시 조회한다."""
        if state == Qt.ApplicationState.ApplicationActive and self.connected and self.isVisible():
            self.refresh_timer.start(0)

    def _refresh_visible(self):
        """탭 표시와 앱 활성화가 겹치면 이벤트 처리 후 보이는 목록만 한 번 읽는다."""
        if self.isVisible():
            self.refresh()

    def refresh(self):
        """진행 중인 페이지 요청을 취소하고 최근 작업부터 다시 조회한다."""
        self.refresh_timer.stop()
        if self.connected:
            self.pending_browser.close()
            self.list_client.close()
            self.activity_client.close()
            self.activity_details.clear()
            self.refresh_rows = []
            self.next_button.setEnabled(False)
            self.list_client.get("/records/timeline")

    def _next_page(self):
        """현재 마지막 ID보다 오래된 작업만 추가한다."""
        if self.before is not None and self.list_client.reply is None:
            self.next_button.setEnabled(False)
            self.list_client.get(f"/records/timeline?before={self.before}")

    def _page_received(self, payload):
        """서버가 반환한 순서와 실제 작업 ID를 보존한다."""
        try:
            data = data_object(payload)
            rows, before = data["records"], data["before"]
            if not isinstance(rows, list) or len(rows) > 200 or (before is not None and type(before) is not int):
                raise ValueError
            # 새 페이지를 검증한 다음 교체한다. 이전 페이지에 있던 선택도 ID로 복원한다.
            if any(type(row["id"]) is not int or row["id"] < 1 for row in rows):
                raise ValueError
            self._show_pending_copies(data.get("pending_copy_count", 0))
            item = self.activities.currentItem()
            selected_id = item.data(Qt.ItemDataRole.UserRole) if item else None
            replacing = self.refresh_rows is not None
            if replacing:
                self.refresh_rows.extend(rows)
                # 여러 페이지를 펼친 상태라면 기존 분량과 선택한 작업까지 다시 읽는다.
                if before is not None and (
                    len(self.refresh_rows) < self.activities.count() or
                    (selected_id is not None and before > selected_id)
                ):
                    self.list_client.get(f"/records/timeline?before={before}")
                    return
                rows, self.refresh_rows = self.refresh_rows, None
            with QSignalBlocker(self.activities):
                if replacing:
                    self.activities.clear()
                dialogs = self.findChildren(RecordDetailsDialog)
                for row in rows:
                    self.activities.addItem("")
                    item = self.activities.item(self.activities.count() - 1)
                    self._display_row(item, row)
                    item.setData(Qt.ItemDataRole.UserRole, row["id"])
                    item.setData(Qt.ItemDataRole.UserRole + 1, row.get("original_file_path"))
                    for dialog in dialogs:
                        if dialog.record_id == str(row["id"]):
                            dialog.sync_materials(read_primary_material(row.get("primary_material")),
                                                  row.get("original_file_path"))
                    if row["id"] == selected_id:
                        self.activities.setCurrentItem(item)
                if self.activities.count() and self.activities.currentRow() < 0:
                    self.activities.setCurrentRow(0)
        except (ValueError, KeyError, TypeError):
            self._error("작업 기록을 확인할 수 없습니다.")
            return
        self.before = before
        self.next_button.setEnabled(before is not None)
        self.status.setText(f"작업 {self.activities.count()}건")
        if replacing:
            self._show_materials(self.activities.currentRow())
            if rows and (rows[0].get("primary_material") or {}).get("kind", "web") == "web":
                self.pending_browser.watch(rows[0]["id"], rows[0].get("process_name"))
            # 실행 파일·시간이 빠진 구형 서버만 최근 200건으로 보완한다.
            if any(not {"process_name", "active_duration_ms"} <= row.keys()
                   or not (row.get("ended_at") or row.get("last_active_at")) for row in rows[:200]):
                self.activity_client.get(f"{ACTIVITY_HISTORY_PATH}?limit=200")

    def _browser_linked(self, record_id, primary, _page, payload):
        """새 방문이 처음 선택한 행과 같은 제목이어도 해당 ID의 행만 보완한다."""
        item = self.activities.item(0)
        if not item or str(item.data(Qt.ItemDataRole.UserRole)) != record_id:
            return
        if item is self.activities.currentItem():
            self.material_client.close()
            self._materials_received(payload)
        else:
            row = item.data(Qt.ItemDataRole.UserRole + 2)
            self._display_row(item, row | {"primary_material": {"kind": primary.kind, "value": primary.value}})

    @staticmethod
    def _display_row(item, row):
        """목록에서 선택 전에도 실제 등록된 1번 자료를 확인할 수 있게 한다."""
        text = f"{format_timestamp(row['started_at'])} · {row['application']} · {row['window_title']}"
        primary = read_primary_material(row.get("primary_material"))
        if primary:
            text += f" · 연결 자료 1 · {primary.value}"
        item.setText(text)
        item.setToolTip(primary.value if primary else "")
        item.setData(Qt.ItemDataRole.UserRole + 2, row)

    def _activity_received(self, payload):
        """보조 API가 준 식별자·시각·실행 파일명만 검증해 서로 다른 작업의 필드가 섞이지 않게 한다."""
        try:
            rows = data_object(payload)["records"]
            if not isinstance(rows, list) or len(rows) > 200:
                return
            details = {}
            for row in rows:
                record_id = row["id"]
                if (type(record_id) is not int or record_id <= 0 or record_id in details
                        or not isinstance(row["process_name"], str) or not row["process_name"].strip()
                        or type(row["active_duration_ms"]) is not int or row["active_duration_ms"] < 0):
                    return
                parse_timestamp(row["ended_at"])
                details[record_id] = {key: row[key] for key in ("process_name", "ended_at", "active_duration_ms")}
                if type(row.get("process_id")) is int and row["process_id"] > 0:
                    details[record_id]["process_id"] = row["process_id"]
        except (KeyError, ValueError, TypeError):
            return
        self.activity_details = details
        # 보조 정보가 늦게 도착해도 이미 연 창은 같은 ID의 정보만 덧붙인다.
        for dialog in self.findChildren(RecordDetailsDialog):
            row = dialog.property("timelineRow")
            if row and row["id"] in details:
                complete = details[row["id"]] | row
                dialog.set_summary(lambda primary, path, row=complete: self._summary(row, path, primary))

    def record_info(self, item):
        """같은 ID에 대해 타임라인에서 직접 받은 값이 있으면 우선한다."""
        row = item.data(Qt.ItemDataRole.UserRole + 2)
        return self.activity_details.get(row["id"], {}) | row

    @staticmethod
    def _summary(row, path, primary):
        """제공된 시각·실행 파일 정보를 표시하고 구형 또는 오래된 행에서는 누락을 명시한다."""
        lines = [f"연결 자료 1 · {primary.value}"] if primary else []
        if path and not (primary and primary.kind == "file" and PureWindowsPath(path) == PureWindowsPath(primary.value)):
            lines.append(f"원본 파일 · {path}")
        lines.append(f"프로그램: {row['application']}")
        process = row.get("process_name") or "서버 미제공"
        if row.get("process_id"):
            process += f" · PID {row['process_id']}"
        lines.extend([f"실행 파일: {process}", f"시작: {format_timestamp(row['started_at'])}"])
        ended = row.get("last_active_at") or row.get("ended_at")
        duration = row.get("active_duration_ms")
        lines.append(f"마지막 활성: {format_timestamp(ended) if ended else '서버 미제공'}")
        lines.append(f"활성 시간: {format_duration(duration) if duration is not None else '서버 미제공'}")
        lines.append(f"창 제목: {row['window_title'] or '(제목 없음)'}")
        return "\n".join(lines)

    def _open_details(self, item):
        """과거 페이지에서도 클릭한 항목의 ID와 생략 전 제목을 그대로 사용한다."""
        if not self.connected:
            return
        row = self.record_info(item)
        path = item.data(Qt.ItemDataRole.UserRole + 1)
        dialog = RecordDetailsDialog(self.list_client.port, row["id"],
                                     lambda primary, path: self._summary(row, path, primary), self,
                                     original_path=path, primary=read_primary_material(row.get("primary_material")))
        dialog.materials_changed.connect(self.refresh)
        dialog.setProperty("timelineRow", item.data(Qt.ItemDataRole.UserRole + 2))
        dialog.open()
        return dialog

    def _open_web_source(self, record_id, source_id, page):
        """목록 아래에서 누른 본문을 같은 기록의 상세 창으로 연다."""
        item = self.activities.currentItem()
        if self.connected and item and str(item.data(Qt.ItemDataRole.UserRole)) == record_id:
            self._open_details(item).show_web_source(record_id, source_id, page)

    def _article_restored(self):
        self._show_materials(self.activities.currentRow())
        self.refresh()

    def refresh_materials(self):
        """차단 규칙 변경 직후 옛 대표 URL을 지운 뒤 목록과 현재 작업의 자료를 다시 읽는다."""
        if self.connected:
            for index in range(self.activities.count()):
                item = self.activities.item(index)
                row = item.data(Qt.ItemDataRole.UserRole + 2)
                if row.get("primary_material") or item.data(Qt.ItemDataRole.UserRole + 1):
                    self._display_row(item, row | {"primary_material": None, "original_file_path": None})
                    item.setData(Qt.ItemDataRole.UserRole + 1, None)
            self._show_materials(self.activities.currentRow(), retry_original=False)
            self.refresh()

    def _show_materials(self, index, *, retry_original=True):
        """다른 작업에는 원본부터 표시하고, 같은 작업 갱신 중에는 이미 보이는 본문 링크를 유지한다."""
        self.recovery.reset()
        self.material_client.close()
        self.material_record_id = None
        self.material_urls = ()
        self.material_urls_changed.emit()
        item = self.activities.item(index)
        enabled = self.connected and item is not None
        self.sources.setEnabled(enabled)
        self.delete_button.setEnabled(enabled)
        self.selection_label.setText(f"선택한 작업 #{item.data(Qt.ItemDataRole.UserRole)}"
                                     if enabled else "선택한 작업 없음")
        if not enabled:
            self.displayed_materials = None
            self.materials.clear()
            self.original.selected()
            return
        record_id = item.data(Qt.ItemDataRole.UserRole)
        path = item.data(Qt.ItemDataRole.UserRole + 1)
        if retry_original:
            self.original.selected(record_id, path)
        row = item.data(Qt.ItemDataRole.UserRole + 2)
        primary = read_primary_material(row.get("primary_material"))
        if not retry_original or self.displayed_materials != (record_id, path, primary):
            self.displayed_materials = None
            self.materials.clear()
            if primary or path:
                self.materials.show_materials(record_id, path, primary=primary)
        self.material_client.get(f"/records/{record_id}/materials")

    def _materials_failed(self, *_):
        """읽기에 실패한 자료의 URL을 차단 대상으로 사용하지 않는다."""
        self.recovery.reset()
        self.material_record_id = None
        self.material_urls = ()
        self.displayed_materials = None
        self.materials.clear()
        self.status.setText("연결 자료를 확인할 수 없습니다. 새로고침해 주세요.")
        self.material_urls_changed.emit()

    def _materials_received(self, payload):
        """해당 작업의 문서·웹 출처를 실제 연결 순서로 표시한다."""
        item = self.activities.currentItem()
        if not item:
            return
        path = item.data(Qt.ItemDataRole.UserRole + 1)
        record_id = item.data(Qt.ItemDataRole.UserRole)
        try:
            data = data_object(payload)
            row = item.data(Qt.ItemDataRole.UserRole + 2)
            path = data.get("original_file_path", path)
            raw = data.get("primary_material", row.get("primary_material"))
            primary = read_primary_material(raw)
            urls = self.materials.show_materials(
                record_id, path, data["documents"], data["web_pages"], primary=primary,
                refresh_failed=data.get("document_refresh_failed") is True,
                last_success=data.get("document_last_success_at"),
            )
            if raw != row.get("primary_material") or path != row.get("original_file_path"):
                self._display_row(item, row | {"primary_material": raw, "original_file_path": path})
                item.setData(Qt.ItemDataRole.UserRole + 1, path)
                for dialog in self.findChildren(RecordDetailsDialog):
                    if dialog.record_id == str(record_id):
                        dialog.sync_materials(primary, path)
        except (ValueError, KeyError, TypeError):
            self._materials_failed()
            return
        self.material_record_id = record_id
        self.material_urls = urls
        self.displayed_materials = (record_id, path, primary)
        if (not (primary or path or data["documents"] or data["web_pages"])
                and str(row.get("process_name")).casefold() in ("chrome.exe", "msedge.exe")):
            self.recovery.check(record_id)
        else:
            self.recovery.reset()
        self.material_urls_changed.emit()

    def delete_selected(self):
        """선택 ID를 사용자에게 확인한 후에만 삭제한다. 취소하면 요청하지 않는다."""
        item = self.activities.currentItem()
        if item is None or self.delete_client.reply is not None:
            return
        record_id = item.data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(self, "작업 삭제", f"작업 #{record_id}와 연결된 저장 자료를 삭제할까요?",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.delete_client.delete(f"/records/{record_id}")

    def delete_all(self):
        """수집 중 새 기록이 생성될 수 있음을 설명하고 전체 삭제 확인을 받는다."""
        if self.delete_client.reply is not None:
            return
        if QMessageBox.question(self, "전체 기록 삭제", "저장된 모든 기록과 검색 자료를 삭제할까요?\n수집 중이면 이후 새 기록이 생성됩니다.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.delete_client.delete("/records?confirm=true")

    def _deleted(self, payload):
        """서버의 삭제 성공을 확인한 뒤 다른 기록·검색 화면도 갱신한다."""
        try:
            data = data_object(payload)
            if data.get("deleted") is not True and not isinstance(data.get("deleted_counts"), dict):
                raise ValueError("Deletion not confirmed")
        except (ValueError, TypeError):
            self._error("삭제 결과를 확인할 수 없습니다. 새로고침해 주세요.")
            return
        self._show_pending_copies(data.get("pending_copy_count", 0))
        self.records_changed.emit()
        self.refresh()

    def _show_pending_copies(self, count):
        """기록 목록 갱신으로 사본 정리 실패 안내가 사라지지 않게 별도 버튼을 쓴다."""
        if type(count) is int and count == 0:
            self.cleanup_button.hide()
            return
        status = f"문서 사본 {count}개 삭제 대기" if type(count) is int and count > 0 else "사본 삭제 상태 미확인"
        self.cleanup_button.setText(f"{status}  ·  파일을 닫고 삭제 재시도")
        self.cleanup_button.setEnabled(self.cleanup_client.reply is None)
        self.cleanup_button.show()

    def _retry_cleanup(self):
        """이미 승인한 사본만 대상으로 재시도하고 새 기록에는 영향을 주지 않는다."""
        if self.connected and self.cleanup_client.reply is None:
            self.cleanup_button.setEnabled(False)
            self.cleanup_client.post("/records/retry-copy-cleanup", b"{}")

    def _cleanup_received(self, payload):
        """정리 결과가 확인되기 전에는 완료로 표시하지 않는다."""
        try:
            data = data_object(payload)
            if data.get("retried") is not True:
                raise ValueError
            self._show_pending_copies(data.get("pending_copy_count", 0))
        except (TypeError, ValueError):
            self._show_pending_copies(None)

    def _error(self, message):
        """이전 상세를 현재 결과로 오인하지 않게 비운다."""
        self.refresh_rows = None
        self.activities.clear()
        self.sources.setEnabled(False)
        self.selection_label.setText("선택한 작업 없음")
        self.materials.clear()
        self.delete_button.setEnabled(False)
        self.next_button.setEnabled(False)
        self.status.setText(message)

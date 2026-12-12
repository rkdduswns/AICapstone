"""Backend 연결, 현재 작업 상태와 최근 저장 기록을 표시하는 화면."""

from PySide6.QtCore import QDateTime, QEvent, QPoint, QSize, Qt, Signal
from PySide6.QtGui import QCloseEvent, QHideEvent, QMouseEvent
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from client.activity_client import ActivityClient
from client.ai_clients import ModelStatusClient
from client.backend_client import BackendClient
from client.browser_setup import show_browser_setup
from client.history_widget import HistoryWidget
from client.ordered_tabs import OrderedTabs
from client.privacy_widget import PrivacyWidget
from client.recent_records import RecentRecordsWidget
from client.record_details import RecordDetailsDialog
from client.search_client import SearchClient
from client.search_presentation import chunk_source
from client.search_widget import SearchWidget
from client.theme import set_role
from client.time_values import format_duration, format_timestamp
from shared.activity import CurrentActivity
from shared.protocol import DEFAULT_PORT
from shared.search import MAX_SEARCH_KEYWORD, SearchRequest


def display_label(text: str) -> QLabel:
    """외부 문자열을 HTML로 해석하지 않고 긴 문자열도 창 너비 안에서 표시한다."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class ConnectionPopup(QFrame):
    """검색창과 관리 화면에서 같은 서버 확인 결과를 독립적으로 펼친다."""

    opening = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self.anchor: QPushButton | None = None
        self.setAccessibleName("서버 연결 상태")
        set_role(self, "card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        heading = QLabel("서버 연결 상태")
        set_role(heading, "heading")
        layout.addWidget(heading)

    def bind(self, button: QPushButton) -> None:
        """같은 버튼으로 다시 접을 수 있도록 실제 표시 상태에 맞춰 화살표를 바꾼다."""
        button.setCheckable(True)
        button.setIconSize(QSize(12, 12))
        button.setIcon(button.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        button.setToolTip("서버 연결 상태 펼치기 · 접기")
        button.clicked.connect(lambda checked: self._toggle(button, checked))

    def _toggle(self, button: QPushButton, checked: bool) -> None:
        """표시만 전환하며 서버 요청은 팝업 안에서 사용자가 직접 시작한다."""
        if not checked:
            self.hide()
            return
        self.anchor = button
        button.setIcon(button.style().standardIcon(QStyle.StandardPixmap.SP_ArrowUp))
        self.opening.emit()
        self._place()
        self.show()

    def _place(self) -> None:
        """오류 문구가 길어져도 버튼이 있는 모니터 안에서 위나 아래로 펼친다."""
        button = self.anchor
        bounds = button.screen().availableGeometry()
        width = min(320, bounds.width())
        height = min(self.layout().totalHeightForWidth(width), bounds.height())
        point = button.mapToGlobal(QPoint())
        x = min(max(point.x(), bounds.left()), bounds.right() - width + 1)
        y = point.y() + button.height() + 4
        if y + height > bounds.bottom() + 1:
            y = max(bounds.top(), point.y() - height - 4)
        self.setGeometry(x, y, width, height)

    def event(self, event: QEvent) -> bool:
        """열어 둔 상태에서 확인 결과가 바뀌면 팝업 높이만 다시 계산한다."""
        result = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible() and self.anchor:
            self._place()
        return result

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """원래 버튼을 다시 누를 때 바깥 클릭이 버튼에 재전달돼 다시 열리는 일을 막는다."""
        if self.anchor and self.anchor.rect().contains(self.anchor.mapFromGlobal(event.globalPosition().toPoint())):
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        super().mousePressEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        """Esc나 바깥 클릭으로 닫아도 상태 버튼을 접힌 모습으로 돌린다."""
        if self.anchor:
            self.anchor.setChecked(False)
            self.anchor.setIcon(self.anchor.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
            self.anchor = None
        super().hideEvent(event)


class MainWindow(QWidget):
    """감지 로직 없이 검증된 현재 상태만 표시하고 실패 시 이전 창 정보를 비운다."""

    check_started = Signal()
    search_invalidated = Signal()

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__()
        self.setWindowTitle("강써치 — 작업 기록")
        self.resize(620, 740)
        layout = QVBoxLayout(self)
        self.connection_popup = ConnectionPopup(self)
        connection_layout = self.connection_popup.layout()
        self.status = display_label("미확인")
        self.checked_at = display_label("마지막 확인: 없음")
        self.button = QPushButton("연결 확인")
        connection_layout.addWidget(self.status)
        connection_layout.addWidget(self.checked_at)
        connection_layout.addWidget(self.button)
        self.current_activity_tab = QWidget()
        current_layout = QVBoxLayout(self.current_activity_tab)
        self.connection_toggle = QPushButton("서버 연결 상태")
        self.connection_popup.bind(self.connection_toggle)
        current_layout.addWidget(self.connection_toggle)
        browser_setup = QPushButton("브라우저 확장 연결")
        browser_setup.clicked.connect(lambda: show_browser_setup(self, port))
        current_layout.addWidget(browser_setup)

        self.privacy = PrivacyWidget(port, self)
        privacy_controls = QHBoxLayout()
        privacy_controls.addWidget(self.privacy.summary, 1)
        privacy_controls.addWidget(self.privacy.toggle)
        layout.addLayout(privacy_controls)
        self.block_notice = display_label("")
        self.block_notice.hide()
        layout.addWidget(self.block_notice)
        self.privacy.block_feedback.connect(self._block_feedback)

        activity = QGroupBox("현재 활성 창")
        activity_layout = QFormLayout(activity)
        self.collection_status = display_label("대기 — Backend 연결을 확인해 주세요.")
        self.application = display_label("—")
        self.process = display_label("—")
        # 긴 제목과 여러 줄을 줄바꿈/스크롤로 확인하며 서식이나 링크로 실행하지 않는다.
        self.window_title = QPlainTextEdit()
        self.window_title.setReadOnly(True)
        self.window_title.setTabChangesFocus(True)
        self.window_title.setMaximumHeight(96)
        self.window_title.setPlainText("—")
        self.activity_updated_at = display_label("마지막 정상 수신: 없음")
        self.started_at = display_label("—")
        self.active_duration = display_label("—")
        activity_layout.addRow("감지 상태", self.collection_status)
        activity_layout.addRow("프로그램", self.application)
        activity_layout.addRow("프로세스", self.process)
        activity_layout.addRow("창 제목", self.window_title)
        activity_layout.addRow("작업 시작 (PC 현지 시각)", self.started_at)
        activity_layout.addRow("누적 활성 시간", self.active_duration)
        activity_layout.addRow(self.activity_updated_at)
        current_layout.addWidget(activity)
        model_controls = QHBoxLayout()
        self.model_button = QPushButton("AI 모델 확인")
        self.model_status = display_label("확인 전")
        self.model_summary = display_label("")
        self.connection_settings = QPushButton("AI 모델 및 브라우저 설정")
        connection_layout.addWidget(self.model_summary)
        connection_layout.addWidget(display_label("브라우저 수집 범위는 확장에서 확인하세요."))
        connection_layout.addWidget(self.connection_settings)
        self.connection_settings.hide()
        self.connection_popup.opening.connect(self._refresh_model_summary)
        model_controls.addWidget(self.model_button)
        model_controls.addWidget(self.model_status, 1)
        current_layout.addLayout(model_controls)
        self.model_client = ModelStatusClient(port, self)
        self.model_client.result.connect(self._show_model_status)
        self.model_button.clicked.connect(self._check_model)
        current_layout.addStretch()
        self.history = HistoryWidget(port, self)
        self.recent = RecentRecordsWidget(port, self)
        self.search = SearchWidget(port, self)
        self.semantic = self.search.semantic
        self.tabs = OrderedTabs("management", {
            "history": (self.history, "전체 작업 기록"),
            "recent": (self.recent, "최근 기록"),
            "search": (self.search, "검색"),
            "activity": (self.current_activity_tab, "현재 작업·연결"),
            "privacy": (self.privacy, "개인정보 설정"),
        })
        self.privacy.search_rules_changed.connect(self._invalidate_search)
        self.privacy.record_rules_changed.connect(self._reload_protected_sources)
        self.history.records_changed.connect(self._records_changed)
        self.history.original.changed.connect(lambda *_: self._records_changed())
        self.recent.original.changed.connect(self.history.original_changed)
        self.recent.original.changed.connect(lambda *_: self._invalidate_search())
        self.block_lookup = SearchClient(port, self)
        self.block_record_id = None
        self.block_lookup.results_received.connect(self._block_lookup_done)
        self.block_lookup.search_failed.connect(self._block_feedback)
        for view in (self.history.activities, self.recent.table, self.search.table, self.semantic.table):
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(lambda pos, view=view: self._record_menu(view, pos))
        self.tabs.page_changed.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)

        self.activity = ActivityClient(port, self)
        self.activity.activity_received.connect(self._show_activity)
        self.activity.activity_failed.connect(self._clear_activity)
        self.backend = BackendClient(port, self)
        self.backend.result.connect(self._show_result)
        self.backend.connection_changed.connect(self._connection_changed)
        self.button.clicked.connect(self.check)

    def _check_model(self) -> None:
        """일반 작업 상태 갱신과 독립적으로 누른 시점에만 답변 모델을 확인한다."""
        self.model_button.setEnabled(False)
        self.model_status.setText("Ollama 확인 중…")
        self._refresh_model_summary()
        self.model_client.check()

    def _refresh_model_summary(self) -> None:
        """기존 AI 확인 결과만 짧게 공유해 서버 상태 팝업을 열 때 자동 설치를 시작하지 않는다."""
        text = self.model_status.text()
        self.model_summary.setText("AI 모델  ·  " + (text if len(text) <= 56 else text[:55] + "…"))

    def _show_model_status(self, message: str) -> None:
        """확인한 상태를 표시한 뒤 다시 점검할 수 있게 한다."""
        self.model_status.setText(message)
        self._refresh_model_summary()
        self.model_button.setEnabled(True)

    def _record_menu(self, view, pos):
        """빈 공간은 무시하고, 우클릭 시점의 작업을 고정해 차단 대상을 정한다."""
        row = view.indexAt(pos).row()
        if row < 0:
            return
        history = None
        if view is self.history.activities:
            view.setCurrentRow(row)
            history = self.history.record_info(view.item(row))
        else:
            view.selectRow(row)
        target = self._block_target(view)
        if target is None:
            return
        key, name, urls = target
        menu = QMenu()
        block = menu.addAction(f"프로그램 차단 · {name}" if name else "프로그램 차단")
        block.setEnabled(self.privacy.connected and bool(name or history))
        url_action = menu.addAction("URL 차단…")

        def update_urls():
            """메뉴가 열린 중 도착한 전체 기록 응답도 우클릭한 작업 ID에 한해 반영한다."""
            nonlocal urls
            if history:
                urls = self.history.material_urls if self.history.material_record_id == key else ()
            supported = self.privacy.urls.editable
            if not supported:
                label = "URL 차단 · 서버 설정 미확인 또는 미지원"
            elif urls:
                label = "URL 차단…"
            elif history and self.history.material_record_id != key:
                label = "URL 차단 · 연결 자료 미확인"
            else:
                label = "URL 차단 · 연결된 URL 없음"
            url_action.setText(label)
            url_action.setEnabled(supported and bool(urls))

        update_urls()
        if history:
            self.history.material_urls_changed.connect(update_urls)
        try:
            chosen = menu.exec(view.viewport().mapToGlobal(pos))
        finally:
            if history:
                self.history.material_urls_changed.disconnect(update_urls)
        if chosen is None or not chosen.isEnabled():
            return
        current = self._block_target(view)
        if not view.isVisible() or current is None or current[0] != key:
            return
        if chosen == url_action:
            addresses = [url for url in urls if url in current[2]]
            if addresses:
                address, ok = QInputDialog.getItem(
                    self, "전체 URL 차단", "차단할 페이지 주소", addresses, 0, False,
                )
                current = self._block_target(view)
                if (ok and address in addresses and view.isVisible() and current
                        and current[0] == key and address in current[2]):
                    self.privacy.block_url(address)
            return
        if chosen != block:
            return
        self.block_lookup.close()
        if name:
            self.privacy.block_program(name)
        else:
            # 과거 목록에는 실행 파일명이 없다. 검색 결과에서 동일한 작업 ID일 때만 적용한다.
            self.block_record_id = str(history["id"])
            self.block_lookup.search(SearchRequest(
                keyword=history["window_title"][:MAX_SEARCH_KEYWORD].strip(),
                active_from=history["started_at"], sort="oldest",
            ))

    def _block_target(self, view):
        """현재 행의 원래 ID·실행 파일·웹 출처만 반환하며 문서 경로나 표시 제목은 제외한다."""
        row = view.currentRow()
        if row < 0:
            return None
        if view is self.history.activities:
            history = self.history.record_info(view.item(row))
            key = history["id"]
            name = history.get("process_name") or next(
                (record.process_name for record in self.recent.records if record.id == str(key)), None
            )
            urls = self.history.material_urls if self.history.material_record_id == key else ()
            return key, name, urls
        if view is self.semantic.table:
            item = view.item(row, 0)
            rank = item.data(Qt.ItemDataRole.UserRole) if item else None
            if type(rank) is not int or not 0 <= rank < len(self.semantic._chunks):
                return None
            chunk = self.semantic._chunks[rank]
            _, kind, address = chunk_source(chunk)
            urls = (address,) if kind == "웹" and address else ()
            return chunk.id, getattr(chunk.source, "process_name", None), urls
        records = self.recent.records if view is self.recent.table else self.search.records
        if row >= len(records):
            return None
        record = records[row]
        # 표시 중인 첫 번째 웹 자료와 최신 페이지가 다르면 각각 선택해서 차단할 수 있다.
        urls = []
        if record.primary_material and record.primary_material.kind == "web":
            urls.append(record.primary_material.value)
        if record.browser and record.browser.url and record.browser.url not in urls:
            urls.append(record.browser.url)
        return record.id, record.process_name, tuple(urls)

    def _block_lookup_done(self, result):
        """제목·시간이 겹쳐도 같은 ID에서 확인된 실행 파일만 차단한다."""
        for record in result.records:
            if record.id == self.block_record_id:
                self.privacy.block_program(record.process_name)
                return
        self._block_feedback("이 작업의 실행 파일명을 확인할 수 없습니다. 개인정보 설정에서 직접 지정해 주세요.")

    def _block_feedback(self, message):
        """작업 목록에서 개인정보 설정 적용 결과를 바로 표시한다."""
        self.block_notice.setText(message)
        self.block_notice.show()

    def check(self) -> None:
        """연결 재확인 동안 이전 조회를 취소해 늦은 결과가 섞이지 않게 한다."""
        if self.backend.reply is not None:
            return
        self.check_started.emit()
        self.search_invalidated.emit()
        self.activity.stop()
        self.recent.set_connected(False)
        self.block_lookup.close()
        self.block_notice.hide()
        self.privacy.set_connected(False)
        self.search.set_connected(False)
        self.history.set_connected(False)
        self._clear_activity("대기 — Backend 연결 확인 중")
        self.status.setText("연결 중")
        self.button.setEnabled(False)
        self.backend.check()

    def _show_result(self, message: str) -> None:
        """연결 결과와 확인 시각은 현재 창 수신 상태와 별도로 표시한다."""
        self.status.setText(message)
        self.checked_at.setText("마지막 확인: " + self._now())
        self.button.setEnabled(True)

    def _connection_changed(self, connected: bool) -> None:
        """표시 문구를 분석하는 대신 검증 결과로 자동 조회 여부를 결정한다."""
        self.recent.set_connected(connected)
        self.privacy.set_connected(connected)
        self.search.set_connected(connected)
        self.history.set_connected(connected)
        if connected:
            self._clear_activity("확인 중 — 현재 창 정보를 기다리고 있습니다.")
            self.activity.start()
            self._tab_changed(self.tabs.currentIndex())
        else:
            self._clear_activity("수신 중단 — Backend 연결을 확인해 주세요.")

    def _tab_changed(self, _index: int) -> None:
        """탭을 바꾸면 같은 작업의 빈 원본 경로도 다시 확인할 수 있게 한다."""
        # 같은 작업도 탭을 다시 열면 빈 경로를 한 번 더 확인한다.
        self.recent.original.selected()
        self.history.original.selected()

    def _records_changed(self) -> None:
        """삭제 후 목록과 이전 검색 결과를 무효화한다."""
        self.recent.refresh()
        self._invalidate_search()

    def _reload_protected_sources(self):
        """차단 규칙이 바뀌면 표시 중인 본문·링크와 옛 조회를 폐기하고 같은 작업을 다시 읽는다."""
        for dialog in self.findChildren(RecordDetailsDialog):
            dialog.close()
        self.recent.refresh_after_rule_change()
        self.history.refresh_materials()

    def _invalidate_search(self):
        """원본이나 차단 규칙이 바뀌면 이전 검색 결과와 답변 요청을 폐기한다."""
        self.search.set_connected(self.recent.connected)
        self.search_invalidated.emit()

    def _show_activity(self, activity: CurrentActivity) -> None:
        """자기 창이면 표시용 직전 샘플을 보여주고, 그 밖의 비수집 상태에서는 정보를 비운다."""
        messages = {
            "collecting": "감지 중 — 현재 창 정보 자동 갱신",
            "self_excluded": ("강써치 사용 중 — 직전 작업 표시" if activity.window
                              else "강써치 사용 중 — 표시할 직전 작업 없음"),
            "no_active_window": "대기 — 활성 창 없음",
            "unsupported": "수집 불가 — 지원하지 않는 창 또는 환경",
            "error": "감지 오류 — 다음 조회에서 다시 확인합니다.",
            "paused": "일시정지 — 작업 기록을 수집하지 않습니다.",
            "blocked": "수집 차단 — 차단된 프로그램의 정보는 표시하지 않습니다.",
        }
        if activity.window is None:
            self._clear_activity(messages[activity.collection_status])
        else:
            self.collection_status.setText(messages[activity.collection_status])
            window = activity.window
            if self.application.text() != window.application:
                self.application.setText(window.application)
            process = f"{window.process_name} · PID {window.process_id}"
            if self.process.text() != process:
                self.process.setText(process)
            title = window.window_title or "(제목 없음)"
            # 동일 창의 반복 응답은 사용자가 선택한 텍스트/스크롤 위치를 초기화하지 않는다.
            if self.window_title.toPlainText() != title:
                self.window_title.setPlainText(title)
            if activity.timing is None:
                self.started_at.setText("시간 정보 없음")
                self.active_duration.setText("시간 정보 없음")
            else:
                # 수신 시각과 분리하고 Backend 누적값만 표시한다. 로컬 타이머로 늘리지 않는다.
                self.started_at.setText(format_timestamp(activity.timing.started_at))
                self.active_duration.setText(format_duration(activity.timing.active_duration_ms))
        self.activity_updated_at.setText("마지막 정상 수신: " + self._now())

    def _clear_activity(self, message: str) -> None:
        """이전 성공 데이터를 현재 감지 결과로 오인하지 않도록 즉시 비운다."""
        self.collection_status.setText(message)
        self.application.setText("—")
        self.process.setText("—")
        self.window_title.setPlainText("—")
        self.started_at.setText("—")
        self.active_duration.setText("—")

    @staticmethod
    def _now() -> str:
        """수신 시각을 표시하며 작업 시작 시각이나 활성 시간으로 사용하지 않는다."""
        return QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm")

    def closeEvent(self, event: QCloseEvent) -> None:
        """화면 종료 이후 자동 조회나 응답 콜백이 남지 않도록 모든 요청을 정리한다."""
        self.connection_popup.hide()
        self.activity.stop()
        self.backend.close()
        self.model_client.close()
        self.recent.set_connected(False)
        self.block_lookup.close()
        self.block_notice.hide()
        self.privacy.set_connected(False)
        self.search.set_connected(False)
        self.history.set_connected(False)
        super().closeEvent(event)

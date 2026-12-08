"""Backend 연결, 현재 작업 상태와 최근 저장 기록을 표시하는 화면."""

from PySide6.QtCore import QDateTime, Qt, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from client.activity_client import ActivityClient
from client.backend_client import BackendClient
from client.documents_widget import DocumentsWidget
from client.history_widget import HistoryWidget
from client.privacy_widget import PrivacyWidget
from client.recent_records import RecentRecordsWidget
from client.search_widget import SearchWidget
from client.semantic_search_widget import SemanticSearchWidget
from client.sessions_widget import SessionsWidget
from client.time_values import format_duration, format_timestamp
from shared.activity import CurrentActivity
from shared.protocol import DEFAULT_PORT


def display_label(text: str) -> QLabel:
    """외부 문자열을 HTML로 해석하지 않고 긴 문자열도 창 너비 안에서 표시한다."""
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


class MainWindow(QWidget):
    """감지 로직 없이 검증된 현재 상태만 표시하고 실패 시 이전 창 정보를 비운다."""

    check_started = Signal()
    search_invalidated = Signal()

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        super().__init__()
        self.setWindowTitle("강써치 — 작업 기록")
        self.resize(620, 740)
        layout = QVBoxLayout(self)
        connection = QGroupBox("Backend 연결 · 마지막 확인 결과")
        connection_layout = QVBoxLayout(connection)
        self.status = display_label("미확인")
        self.checked_at = display_label("마지막 확인: 없음")
        self.button = QPushButton("연결 확인")
        connection_layout.addWidget(self.status)
        connection_layout.addWidget(self.checked_at)
        connection_layout.addWidget(self.button)
        layout.addWidget(connection)

        self.privacy = PrivacyWidget(port, self)
        privacy_controls = QHBoxLayout()
        privacy_controls.addWidget(self.privacy.summary, 1)
        privacy_controls.addWidget(self.privacy.toggle)
        layout.addLayout(privacy_controls)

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
        self.tabs = QTabWidget()
        self.tabs.addTab(activity, "현재 작업")
        self.recent = RecentRecordsWidget(port, self)
        self.tabs.addTab(self.recent, "최근 기록")
        self.documents = DocumentsWidget(port, self)
        self.tabs.addTab(self.documents, "문서 관리")
        self.sessions = SessionsWidget(port, self)
        self.tabs.addTab(self.sessions, "세션 기록")
        self.recent.document_requested.connect(self._open_document_for_record)
        self.documents.record_linked.connect(lambda *_: self._records_changed())
        self.tabs.addTab(self.privacy, "개인정보 보호")
        self.search = SearchWidget(port, self)
        self.tabs.addTab(self.search, "조건 검색")
        self.semantic = SemanticSearchWidget(parent=self, port=port)
        self.tabs.addTab(self.semantic, "의미 검색")
        self.history = HistoryWidget(port, self)
        self.tabs.addTab(self.history, "전체 작업 기록")
        self.history.records_changed.connect(self._records_changed)
        self.history.original.changed.connect(lambda *_: self._records_changed())
        self.recent.original.changed.connect(self.history.original_changed)
        self.recent.original.changed.connect(lambda *_: self._invalidate_search())
        self.tabs.currentChanged.connect(self._tab_changed)
        layout.addWidget(self.tabs, 1)

        self.activity = ActivityClient(port, self)
        self.activity.activity_received.connect(self._show_activity)
        self.activity.activity_failed.connect(self._clear_activity)
        self.backend = BackendClient(port, self)
        self.backend.result.connect(self._show_result)
        self.backend.connection_changed.connect(self._connection_changed)
        self.button.clicked.connect(self.check)

    def check(self) -> None:
        """연결 재확인 동안 이전 조회를 취소해 늦은 결과가 섞이지 않게 한다."""
        if self.backend.reply is not None:
            return
        self.check_started.emit()
        self.search_invalidated.emit()
        self.activity.stop()
        self.recent.set_connected(False)
        self.documents.set_connected(False)
        self.sessions.set_connected(False)
        self.privacy.set_connected(False)
        self.search.set_connected(False)
        self.semantic.set_connected(False)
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
        self.documents.set_connected(connected)
        self.sessions.set_connected(connected)
        self.privacy.set_connected(connected)
        self.search.set_connected(connected)
        self.semantic.set_connected(connected)
        self.history.set_connected(connected)
        if connected:
            self._clear_activity("확인 중 — 현재 창 정보를 기다리고 있습니다.")
            self.activity.start()
            self._tab_changed(self.tabs.currentIndex())
        else:
            self._clear_activity("수신 중단 — Backend 연결을 확인해 주세요.")

    def _tab_changed(self, index: int) -> None:
        """최근 기록 탭을 사용할 때 조회하며 현재 창 폴링과 분리한다."""
        # 같은 작업도 탭을 다시 열면 빈 경로를 한 번 더 확인한다.
        self.recent.original.selected()
        self.history.original.selected()
        if self.tabs.widget(index) is self.recent:
            self.recent.load_if_needed()
        elif self.tabs.widget(index) is self.documents:
            self.documents.load_if_needed()
        elif self.tabs.widget(index) is self.sessions:
            self.sessions.load_if_needed()
        elif self.tabs.widget(index) is self.history:
            self.history.load_if_needed()

    def _open_document_for_record(self, record) -> None:
        """최근 기록에서 명시적으로 선택한 작업을 문서 관리 화면의 연결 대상으로 전달한다."""
        if not self.documents.set_target_record(record):
            return
        self.tabs.setCurrentWidget(self.documents)
        self.documents.load_if_needed()

    def _records_changed(self) -> None:
        """삭제 후 목록과 이전 검색 결과를 무효화한다."""
        self.recent.refresh()
        if self.sessions.connected and self.sessions.loaded:
            self.sessions.refresh()
        self._invalidate_search()

    def _invalidate_search(self):
        """원본이 교체되면 이전 출처를 가리키는 검색 요청을 취소한다."""
        self.search.client.close()
        self.semantic.set_connected(self.recent.connected)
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
        return QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")

    def closeEvent(self, event: QCloseEvent) -> None:
        """화면 종료 이후 자동 조회나 응답 콜백이 남지 않도록 모든 요청을 정리한다."""
        self.activity.stop()
        self.backend.close()
        self.recent.set_connected(False)
        self.documents.set_connected(False)
        self.sessions.set_connected(False)
        self.privacy.set_connected(False)
        self.search.set_connected(False)
        self.semantic.set_connected(False)
        self.history.set_connected(False)
        super().closeEvent(event)

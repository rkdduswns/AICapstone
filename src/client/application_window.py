"""일반 Client의 검색 화면과 기존 관리 화면을 한 창에서 전환한다."""

import sys

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QAction, QCloseEvent, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QPushButton,
    QScrollArea,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from client.ai_clients import RAGClient
from client.compact_search_window import CompactAnswer, CompactSearchWindow
from client.record_details import RecordDetailsDialog
from client.search_presentation import chunk_metadata
from client.theme import apply_client_style, set_role
from client.window import MainWindow
from client.window_geometry import fit_window
from shared.protocol import DEFAULT_PORT
from shared.search import MAX_SEARCH_KEYWORD


class ApplicationWindow(QWidget):
    """관리 화면 인스턴스를 유지하고 일반 실행은 작은 검색 화면에서 시작한다."""

    def __init__(self, port: int = DEFAULT_PORT) -> None:
        """기존 API 클라이언트를 관리 화면에 한 번만 구성한다."""
        super().__init__()
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.background = False
        self.tray = None
        apply_client_style(self)
        self.setWindowTitle("강써치 — 검색")
        self._management_open = False
        self._search_size = QSize(440, 112)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.search = CompactSearchWindow(desktop_actions=True)
        self.rag = RAGClient(port, self)
        self.rag.answer_received.connect(self._answer_ready)
        self.rag.answer_failed.connect(self._answer_failed)
        self.search.search_cancelled.connect(lambda _identifier: self.rag.close())
        layout.addWidget(self.search)

        self.management_panel = QWidget()
        management_layout = QVBoxLayout(self.management_panel)
        management_layout.setContentsMargins(0, 0, 0, 0)
        self.back_button = QPushButton("검색으로 돌아가기")
        set_role(self.back_button, "secondary")
        management_layout.addWidget(self.back_button)
        self.management = MainWindow(port)
        # 작은 작업 영역에서는 관리 화면을 스크롤해 맨 아래 기능에도 접근한다.
        self.management_scroll = QScrollArea()
        self.management_scroll.setWidgetResizable(True)
        self.management_scroll.setWidget(self.management)
        management_layout.addWidget(self.management_scroll, 1)
        layout.addWidget(self.management_panel)
        self.management_panel.hide()

        # 관리 탭과 같은 순서로 메뉴를 구성한다.
        self.management_actions: dict[int, QAction] = {}
        self.search.main_menu.addSeparator()
        for index in range(self.management.tabs.count()):
            label = self.management.tabs.tabText(index)
            action = self.search.main_menu.addAction(label)
            action.setData(index)
            action.triggered.connect(
                lambda _checked=False, item=action: self.show_management(item.data()),
            )
            self.management_actions[index] = action
        self.management.tabs.tabBar().tabMoved.connect(self._move_management_action)
        self.search.connection_button.show()
        self.management.connection_popup.bind(self.search.connection_button)
        self.management.check_started.connect(self._connection_check_started)
        self.management.backend.connection_changed.connect(self._connection_changed)
        self.management.search_invalidated.connect(self.rag.close)
        self.management.search_invalidated.connect(self.search.reset_request)
        self.search.query.setPlaceholderText("기록 제목이나 질문을 입력하세요")
        self.search.query.setToolTip("질문을 입력하고 Enter를 누르세요. 제목으로 찾으려면 Alt+F를 누르세요.")
        self.search.search_button.setToolTip("Enter로 저장된 웹 페이지와 PDF, DOCX 본문에 대해 질문합니다.")
        self.search.records_button.clicked.connect(self._search_records)
        self.search.related_button.clicked.connect(lambda: self._search_records(body_only=True))
        self.management.connection_settings.show()
        self.management.connection_settings.clicked.connect(self._show_connection_settings)
        self.search.open_record_action.triggered.connect(self._open_linked_record)
        self.search.preferred_size_changed.connect(self._resize_search)
        self.search.search_requested.connect(self.rag.ask)
        self.back_button.clicked.connect(self.show_search)
        fit_window(self, self._search_size)

    def _move_management_action(self, source: int, destination: int) -> None:
        """탭에 대응하는 메뉴 항목만 이동하고 별도로 추가한 종료·설정 항목은 자리를 지킨다."""
        menu = self.search.main_menu
        actions = list(self.management_actions.values())
        target = menu.actions().index(actions[0]) + destination
        moved = actions.pop(source)
        actions.insert(destination, moved)
        menu.removeAction(moved)
        remaining = menu.actions()
        menu.insertAction(remaining[target] if target < len(remaining) else None, moved)
        for index, action in enumerate(actions):
            action.setData(index)
            self.management_actions[index] = action

    def _show_connection_settings(self) -> None:
        """서버 확인과 모델 준비, 확장 권한 설정은 서로 다른 단계임을 구분한다."""
        self.show_management(self.management.tabs.indexOf(self.management.current_activity_tab))

    def _search_records(self, *, body_only: bool = False) -> None:
        """좁은 창에서 요청한 전체 기간 검색에는 직전 관리 화면의 조건을 적용하지 않는다."""
        widget = self.management.search
        keyword = self.search.query.text().strip()
        if not body_only and len(keyword) > MAX_SEARCH_KEYWORD:
            self.search.show_request_error(f"기록 검색어는 {MAX_SEARCH_KEYWORD}자까지 입력해 주세요.")
            return
        self.show_management(self.management.tabs.indexOf(widget))
        if widget.cancel_button.isEnabled():
            widget.cancel()
        widget.results.setCurrentWidget(widget.record_results)
        widget.process_name.clear()
        widget.source.setCurrentIndex(0)
        widget.period.setCurrentIndex(0)
        widget.order.setCurrentIndex(0)
        widget.keyword.setText(keyword)
        widget.keyword.setFocus()
        if body_only:
            widget.search_body()
        else:
            widget.search()

    def _open_linked_record(self) -> None:
        """근거의 명시적 작업 ID로 상세를 열고 재연결 시 최근 기록과 함께 닫는다."""
        chunk = self.search.linked_evidence()
        if chunk is None:
            return
        recent = self.management.recent
        dialog = RecordDetailsDialog(recent.client.port, chunk.context_id,
                                     "선택한 출처 정보\n" + chunk_metadata(chunk), recent,
                                     original_path=chunk.source.original_file_path,
                                     browser=chunk.source.browser, document=chunk.source.document)
        self.management.search_invalidated.connect(dialog.reject)
        dialog.open()

    def _connection_check_started(self) -> None:
        """실제 건강 확인 요청을 시작할 때만 대기 상태를 표시한다."""
        self.search.connection_button.setText("연결 확인 중")

    def _connection_changed(self, connected: bool) -> None:
        """작업·보호 상태 폴링과 별개로 마지막 서버 연결 확인 결과만 표시한다."""
        self.search.connection_button.setText("연결됨" if connected else "연결 확인 실패")

    def enable_background(self) -> None:
        """일반 실행에만 트레이와 종료 메뉴를 추가하고 Windows 원본 창에 감지 제외 표식을 단다."""
        self.background = True
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            mark = ctypes.windll.user32.SetPropW
            mark.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.HANDLE]
            mark(int(self.winId()), "GangSearch.Desktop.Window", 1)
        self.search.main_menu.addAction("강써치 종료", self.quit_application)
        if QSystemTrayIcon.isSystemTrayAvailable():
            QApplication.instance().setQuitOnLastWindowClosed(False)
            self.tray = QSystemTrayIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_FileDialogContentsView), self)
            self.tray.setToolTip("강써치")
            menu = QMenu(self)
            menu.addAction("강써치 열기", self.restore_window)
            menu.addAction("강써치 종료", self.quit_application)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(lambda reason: self.restore_window() if reason in (
                QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick) else None)
            self.tray.messageClicked.connect(self.restore_window)
            self.tray.show()

    def restore_window(self) -> None:
        """트레이·알림·중복 실행 모두 대기 중인 화면을 그대로 복원한다."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit_application(self) -> None:
        """명시적으로 종료할 때만 통신·소유 서버를 정리한다."""
        self.background = False
        self.close()
        QApplication.instance().quit()

    def _notify_answer(self, message: str) -> None:
        """숨겨진 창의 결과만 알리고 질문·문서·답변 원문은 알림에 넣지 않는다."""
        if self.background and (not self.isVisible() or self.isMinimized()):
            if self.tray and QSystemTrayIcon.supportsMessages():
                self.tray.showMessage("강써치", message)
            else:
                self.restore_window()
                QApplication.alert(self)

    def _answer_ready(self, request_id: int, result: CompactAnswer) -> None:
        """현재 요청의 답변을 보관한 뒤 닫혀 있는 창에 완료를 알린다."""
        if request_id == self.search._pending_id:
            self.search.receive_result(request_id, result)
            self._notify_answer("질문 처리가 완료되었습니다.")

    def _answer_failed(self, request_id: int, message: str) -> None:
        """서버/모델 오류를 표시하고 원문 오류나 가상 답변을 대신 채우지 않는다."""
        if request_id != self.search._pending_id:
            return
        self.search.receive_result(request_id, CompactAnswer("error"))
        self.search.show_request_error(message)
        self._notify_answer("질문을 처리하지 못했습니다. 창에서 확인해 주세요.")

    def _resize_search(self, target: QSize) -> None:
        """검색 상태의 목표 크기를 보관하고 검색 화면이 열려 있을 때 적용한다."""
        self._search_size = target
        if not self._management_open:
            fit_window(self, target)

    def show_management(self, index: int = 0) -> None:
        """같은 연결과 탭을 사용해 선택한 관리 화면을 연다."""
        self.management.connection_popup.hide()
        self._management_open = True
        self.search.hide()
        self.management.tabs.setCurrentIndex(index)
        self.management_panel.show()
        fit_window(self, QSize(620, 780))
        self.back_button.setFocus()

    def show_search(self) -> None:
        """입력과 답변을 유지한 검색 화면의 크기로 돌아간다."""
        self.management.connection_popup.hide()
        self._management_open = False
        self.management_panel.hide()
        self.search.show()
        fit_window(self, self._search_size)
        self.search.query.setFocus()

    def changeEvent(self, event: QEvent) -> None:
        """시스템 단축키가 최대화를 요청해도 검색창은 기존 펼침 크기를 유지한다."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMaximized():
            self.showNormal()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """관리 화면의 Esc는 검색으로 돌아가고 다른 키는 기본 처리에 맡긴다."""
        if event.key() == Qt.Key.Key_Escape and self._management_open:
            self.show_search()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        """두 화면이 소유한 통신과 대기 중인 검색을 종료한다."""
        self.management.connection_popup.hide()
        if self.background and (self.tray or self.search._pending_id is not None):
            event.ignore()
            if self.tray:
                self.hide()
            else:
                self.showMinimized()
            return
        self.rag.close()
        self.search.close()
        self.management.close()
        super().closeEvent(event)

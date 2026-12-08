"""세션별 작업 기록과 연결 자료를 조회하고 선택한 작업을 삭제하는 화면."""

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from client.json_request import JsonRequest


class SessionsWidget(QWidget):
    """Backend의 실제 세션·활동·자료 응답을 표시하는 관리 화면."""

    def __init__(self, port: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.connected = False
        self.loaded = False
        self._sessions: list[dict] = []
        self._detail: dict | None = None
        self._pending_detail_id: int | None = None
        self.client = JsonRequest(port, self)
        self.client.received.connect(self._received)
        self.client.failed.connect(self._failed)

        layout = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(QLabel("세션별 작업 흐름과 실제 연결된 자료를 확인합니다."), 1)
        self.refresh_button = QPushButton("새로고침")
        self.refresh_button.clicked.connect(self.refresh)
        header.addWidget(self.refresh_button)
        layout.addLayout(header)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.sessions = QListWidget()
        self.sessions.setObjectName("sessionList")
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(QLabel("세션 내 작업 기록"))
        self.activities = QListWidget()
        self.activities.setObjectName("sessionActivities")
        right_layout.addWidget(self.activities, 1)
        right_layout.addWidget(QLabel("연결된 문서·웹 자료"))
        self.materials = QTextBrowser()
        self.materials.setOpenExternalLinks(False)
        right_layout.addWidget(self.materials, 1)
        splitter.addWidget(self.sessions)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        footer = QHBoxLayout()
        self.status = QLabel("Backend 연결을 확인해 주세요.")
        self.status.setWordWrap(True)
        self.delete_button = QPushButton("선택한 작업 삭제")
        self.delete_button.setEnabled(False)
        self.delete_button.clicked.connect(self.delete_selected)
        footer.addWidget(self.status, 1)
        footer.addWidget(self.delete_button)
        layout.addLayout(footer)

        self.sessions.currentItemChanged.connect(self._session_selected)
        self.activities.currentItemChanged.connect(self._activity_selected)

    def set_connected(self, connected: bool) -> None:
        self.connected = connected
        self.refresh_button.setEnabled(connected)
        if not connected:
            self.client.close()
            self._pending_detail_id = None
            self.loaded = False
            self.status.setText("Backend 연결을 확인해 주세요.")
            self.delete_button.setEnabled(False)
        else:
            self.status.setText("연결됨 — 세션을 조회할 수 있습니다.")

    def load_if_needed(self) -> None:
        if self.connected and not self.loaded and self.client.reply is None:
            self.refresh()

    def refresh(self) -> None:
        if not self.connected or self.client.reply is not None:
            return
        self.loaded = False
        self._detail = None
        self._pending_detail_id = None
        self.sessions.clear()
        self.activities.clear()
        self.materials.clear()
        self.delete_button.setEnabled(False)
        self.status.setText("세션 목록 조회 중…")
        self.client.get("/sessions?limit=200")

    def _received(self, raw: bytes) -> None:
        try:
            envelope = json.loads(raw.decode("utf-8"))
            if not isinstance(envelope, dict) or envelope.get("ok") is not True:
                raise ValueError("서버 응답 형식이 올바르지 않습니다.")
            data = envelope.get("data")
            if not isinstance(data, dict):
                raise ValueError("서버 응답 데이터가 올바르지 않습니다.")

            if self._pending_detail_id is not None and self._pending_detail_id < 0:
                deleted_id = -self._pending_detail_id
                if data.get("deleted") is not True or data.get("record_id") != deleted_id:
                    raise ValueError("삭제 결과를 확인할 수 없습니다.")
                self._pending_detail_id = None
                self.status.setText("작업과 연결 자료를 삭제했습니다. 세션 목록 갱신 중…")
                self.refresh()
                return
            if self._pending_detail_id is not None:
                self._show_detail(data)
                return

            sessions = data.get("sessions")
            if not isinstance(sessions, list):
                raise ValueError("세션 목록이 올바르지 않습니다.")
            self._sessions = sessions
            self.sessions.clear()
            for session in sessions:
                session_id = session.get("id")
                if type(session_id) is not int or session_id < 1:
                    continue
                label = (
                    f"{session.get('started_at', '시간 정보 없음')}  "
                    f"({session.get('activity_count', 0)}개 작업)"
                )
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, session_id)
                self.sessions.addItem(item)
            self.loaded = True
            self.status.setText(f"세션 {self.sessions.count()}개")
            if self.sessions.count():
                self.sessions.setCurrentRow(0)
            else:
                self.activities.clear()
                self.materials.setPlainText("연결된 자료가 없습니다.")
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, AttributeError) as exc:
            self.status.setText(f"응답 처리 실패: {exc}")

    def _session_selected(self, current: QListWidgetItem | None, _previous) -> None:
        if current is None or not self.connected or self.client.reply is not None:
            return
        session_id = current.data(Qt.ItemDataRole.UserRole)
        if type(session_id) is not int:
            return
        self._pending_detail_id = session_id
        self.activities.clear()
        self.materials.clear()
        self.delete_button.setEnabled(False)
        self.status.setText("세션 상세 조회 중…")
        self.client.get(f"/sessions/{session_id}?limit=200&offset=0")

    def _show_detail(self, data: dict) -> None:
        self._detail = data
        self._pending_detail_id = None
        activities = data.get("activities", [])
        self.activities.clear()
        for record in activities if isinstance(activities, list) else []:
            record_id = record.get("id")
            if type(record_id) is not int or record_id < 1:
                continue
            title = record.get("window_title") or "(제목 없음)"
            application = record.get("application") or "알 수 없는 프로그램"
            started = record.get("started_at") or ""
            item = QListWidgetItem(f"{application} · {title}\n{started}")
            item.setData(Qt.ItemDataRole.UserRole, record_id)
            self.activities.addItem(item)

        materials = data.get("materials", {})
        lines = []
        if isinstance(materials, dict):
            for document in materials.get("documents", []):
                lines.append(f"[문서] {document.get('file_name', '이름 없음')}")
            for page in materials.get("web_pages", []):
                lines.append(f"[웹] {page.get('page_title') or page.get('url', '제목 없음')}")
                lines.append(f"    {page.get('url', '')}")
        self.materials.setPlainText("\n".join(lines) if lines else "연결된 자료가 없습니다.")
        self.status.setText(f"작업 {self.activities.count()}개 · 자료 {len(lines)}개")
        self.delete_button.setEnabled(self.activities.count() > 0)
        if self.activities.count():
            self.activities.setCurrentRow(0)

    def _activity_selected(self, current: QListWidgetItem | None, _previous) -> None:
        self.delete_button.setEnabled(self.connected and current is not None)

    def delete_selected(self) -> None:
        item = self.activities.currentItem()
        if not self.connected or item is None or self.client.reply is not None:
            return
        record_id = item.data(Qt.ItemDataRole.UserRole)
        if type(record_id) is not int or record_id < 1:
            return
        answer = QMessageBox.question(
            self,
            "작업 기록 삭제",
            "선택한 작업 기록과 연결된 문서·검색 자료를 삭제할까요?\n이 작업은 되돌릴 수 없습니다.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._pending_detail_id = -record_id
        self.delete_button.setEnabled(False)
        self.status.setText("선택한 작업과 연결 자료 삭제 중…")
        self.client.delete(f"/records/{record_id}")

    def _failed(self, kind: str, status: int) -> None:
        if self._pending_detail_id is not None and self._pending_detail_id < 0:
            self._pending_detail_id = None
        elif self._pending_detail_id is not None:
            self._pending_detail_id = None
        self.status.setText(
            f"요청 실패: {kind}" + (f" (HTTP {status})" if status else "")
        )
        self.delete_button.setEnabled(self.connected and self.activities.currentItem() is not None)

    def closeEvent(self, event) -> None:
        self.client.close()
        super().closeEvent(event)

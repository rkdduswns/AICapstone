"""최근 기록과 전체 작업 기록에서 출처 연결 옵션을 공유한다."""

import json
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QMessageBox,
    QPushButton,
)

from client.documents_client import DocumentsClient
from client.json_request import JsonRequest
from client.theme import set_role
from shared.browser_values import normalize_http_url


class SourceOptions(QFrame):
    """파일 선택과 브라우저 확장의 URL 등록 경로를 같은 하위 패널에 표시한다."""

    def __init__(self, toggle):
        super().__init__(toggle.parentWidget())
        set_role(self, "card")
        set_role(toggle, "quiet")
        toggle.setCheckable(True)
        toggle.toggled.connect(self.setVisible)
        layout = QHBoxLayout(self)
        self.file = QPushButton("파일 선택")
        self.url = QPushButton("브라우저 작업에 URL 등록")
        self.url.setToolTip("Chrome·Edge에서 주소를 열고 현재 브라우저 작업에 연결합니다.")
        self.url.clicked.connect(self._open_registration)
        layout.addWidget(self.file)
        layout.addWidget(self.url)
        self.hide()

    def _open_registration(self):
        """URL을 사용자 요청으로만 열고 확장이 실제로 관측한 탭에서 등록을 마치게 한다."""
        dialog = QInputDialog(self)
        dialog.setWindowTitle("URL 등록")
        dialog.setLabelText(
            "열 주소를 입력하세요. Chrome·Edge에서 강써치 확장의 ‘현재 탭 URL 연결’을 누르면 "
            "해당 브라우저 작업에 저장됩니다. 본문도 확장에서 저장할 수 있습니다.\n"
            "선택한 과거 작업에 URL을 직접 추가하는 기능은 아직 없습니다."
        )
        dialog.setOkButtonText("브라우저에서 계속")
        if not dialog.exec():
            return
        try:
            url = normalize_http_url(dialog.textValue().strip())
        except ValueError as error:
            QMessageBox.warning(self, "URL 등록", str(error))
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            QMessageBox.warning(self, "URL 등록", "브라우저에서 주소를 열 수 없습니다.")


class OriginalFileEditor(QObject):
    """사용자가 선택한 파일만 전송하고 재방문 조회와 수동 변경의 수명을 분리한다."""

    changed = Signal(object, str)
    failed = Signal(str)

    def __init__(self, port, parent):
        super().__init__(parent)
        self.paths = JsonRequest(port, self)
        self.retry = JsonRequest(port, self)
        self.retry.timer.setInterval(30000)
        self.documents = DocumentsClient(port, self)
        self.documents.document_uploaded.connect(lambda doc: self.changed.emit(int(doc.record_id), doc.file_path))
        self.documents.documents_failed.connect(self.failed.emit)
        self.paths.received.connect(self._path_saved)
        self.paths.failed.connect(lambda *_: self.failed.emit("원본 변경에 실패했습니다. 기록을 새로고침해 주세요."))
        self.retry.received.connect(self._retried)
        self.pending = None
        self.selection = None

    def close(self):
        """연결이 바뀌면 이전 서버의 응답과 선택을 버린다."""
        for client in (self.paths, self.retry, self.documents):
            client.close()
        self.pending = self.selection = None

    def selected(self, record_id=None, path=None):
        """빈 경로인 작업에 다시 들어올 때마다 해당 ID만 재확인한다."""
        if self.selection == (record_id, path):
            return
        self.selection = (record_id, path)
        self.retry.close()
        if record_id and not path:
            self.retry.post(f"/records/{record_id}/retry-original", b"{}")

    def choose(self, record_id, previous):
        """선택한 PDF·DOCX는 다시 업로드하고 그 외 형식은 경로만 전송한다."""
        if self.paths.reply or self.documents.reply:
            return
        path, _ = QFileDialog.getOpenFileName(self.parent(), "원본 파일 찾기·변경", previous or "")
        if not path:
            return
        self.retry.close()
        if Path(path).suffix.lower() in (".pdf", ".docx"):
            self.documents.upload(path, str(record_id), replace_original=True, previous=previous)
        else:
            self.pending = (record_id, path)
            self.paths.put(f"/records/{record_id}/original-file",
                           json.dumps({"file_path": path, "previous": previous}).encode())

    def _path_saved(self, payload):
        """저장이 확인된 작업과 경로만 화면에 반영한다."""
        if self.pending and json.loads(payload).get("ok") is True:
            self.changed.emit(*self.pending)
        self.pending = None

    def _retried(self, payload):
        """신뢰할 경로가 없으면 선택기를 자동으로 띄우지 않는다."""
        data = json.loads(payload)
        if data.get("path") and self.selection == (data["record_id"], None):
            self.changed.emit(data["record_id"], data["path"])

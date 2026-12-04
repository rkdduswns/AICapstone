"""최근 기록과 세션에서 같은 파일 선택·재연결 경로를 사용한다."""

import json
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QLabel

from client.documents_client import DocumentsClient
from client.json_request import JsonRequest


def web_link_hint() -> QLabel:
    """브라우저에서 확인한 탭을 실제 활성 작업에 연결하는 방법을 안내한다."""
    hint = QLabel("URL 연결은 Chrome·Edge에서 해당 페이지를 연 뒤 강써치 확장의 "
                  "‘출처 연결 옵션’을 사용하세요. 열린 브라우저 작업에 연결됩니다.")
    hint.setWordWrap(True)
    return hint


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

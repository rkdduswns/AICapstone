"""과거 미연결 작업에서 사용자가 확인한 이전 방문 자료만 복구한다."""

import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QMessageBox, QPushButton

from client.json_request import JsonRequest
from client.record_details import data_object
from shared.browser_values import normalize_http_url


class BrowserRecoveryButton(QPushButton):
    """같은 브라우저와 제목으로 찾은 후보가 한 개일 때만 연결 동작을 표시한다."""

    linked = Signal()

    def __init__(self, port, parent):
        super().__init__("이전 방문 자료 연결…", parent)
        self.lookup = JsonRequest(port, self)
        self.lookup.received.connect(self._found)
        self.write = JsonRequest(port, self)
        self.write.received.connect(self._saved)
        self.write.failed.connect(self._failed)
        self.clicked.connect(self._confirm)
        self.reset()

    def reset(self):
        """선택이 바뀌면 이전 조회와 확인 중이던 후보를 폐기한다."""
        self.hide()
        self.lookup.close()
        self.record_id = None
        self.candidate = None

    def check(self, record_id):
        """본문이나 주소를 받기 전에 서버가 대상 작업과 이전 방문의 일치 여부를 판정한다."""
        self.reset()
        self.record_id = record_id
        self.lookup.get(f"/records/{record_id}/browser-recovery", desktop=True)

    def _found(self, payload):
        """복구 기능이 없는 서버나 불완전한 응답에서는 버튼을 표시하지 않는다."""
        try:
            candidate = data_object(payload)["candidate"]
            if not self.record_id or not isinstance(candidate, dict):
                return
            source_id, url, has_content = candidate["source_id"], candidate["url"], candidate["has_content"]
            if (type(source_id) is not int or not 0 < source_id < 2**63
                    or not isinstance(url, str) or type(has_content) is not bool):
                return
            normalize_http_url(url)
        except (KeyError, TypeError, ValueError):
            return
        self.candidate = (self.record_id, source_id, url, has_content)
        self.setToolTip(url)
        self.show()

    def _confirm(self):
        """같은 제목의 다른 탭일 수 있어 주소와 이전 본문 사용 여부를 먼저 확인받는다."""
        target = self.candidate
        if not target or self.write.reply is not None:
            return
        record_id, source_id, url, has_content = target
        materials = "주소와 당시 저장한 본문을" if has_content else "주소를"
        answer = QMessageBox.question(
            self, "이전 방문 자료 연결",
            f"이전 방문에서 같은 제목의 페이지를 찾았습니다.\n\n{url}\n\n"
            f"이 페이지의 {materials} 작업 #{record_id}에 연결할까요?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes or target != self.candidate:
            return
        self.setEnabled(False)
        body = {"source_id": source_id, "expected_url": url, "has_content": has_content}
        self.write.put(f"/records/{record_id}/browser-recovery", json.dumps(body).encode())

    def _saved(self, payload):
        """서버가 연결을 확인한 뒤 목록과 상세를 실제 저장값으로 다시 읽는다."""
        try:
            if data_object(payload).get("linked") is not True:
                raise ValueError
        except (TypeError, ValueError):
            self._failed()
            return
        self.setEnabled(True)
        self.reset()
        self.linked.emit()

    def _failed(self, *_):
        """동시 변경이나 차단으로 후보가 달라진 경우 기존 제안을 제거한다."""
        self.setEnabled(True)
        self.reset()
        QMessageBox.warning(self, "이전 방문 자료 연결", "연결 결과를 확인하려면 작업 기록을 새로고침해 주세요.")

"""목록 응답 뒤에 저장된 최신 브라우저 작업의 URL과 본문을 확인한다."""

from PySide6.QtCore import QTimer, Signal

from client.json_request import JsonRequest
from client.record_details import data_object
from client.records_client import read_primary_material
from client.url_values import read_browser


class PendingBrowserLink(JsonRequest):
    """확장이 출처를 저장하는 동안 목록 전체 대신 처음 비어 있던 한 작업만 다시 읽는다."""

    linked = Signal(str, object, object, bytes)

    def __init__(self, port, parent):
        super().__init__(port, parent)
        self.retry = QTimer(self)
        self.retry.setSingleShot(True)
        self.retry.setInterval(2000)
        self.retry.timeout.connect(self._fetch)
        self.received.connect(self._received)
        self.record_id = None

    def watch(self, record_id, process_name):
        """실제 저장 ID가 있는 Chrome·Edge 작업만 상세 창과 같은 횟수로 재확인한다."""
        self.close()
        key = str(record_id)
        if (not self.parent().isVisible()
                or not isinstance(process_name, str) or process_name.casefold() not in ("chrome.exe", "msedge.exe")
                or not key.isascii() or not key.isdecimal() or len(key) > 19 or not 0 < int(key) < 2**63):
            return
        self.record_id = key
        self.remaining = 5
        self.last_link = None
        self.retry.start()

    def _fetch(self):
        """다른 탭이나 검색 화면으로 이동했다면 다음에 목록을 열 때 새로 확인한다."""
        if self.record_id and self.parent().isVisible():
            self.remaining -= 1
            self.get(f"/records/{self.record_id}/materials")

    def _received(self, payload):
        """작업 ID가 일치하고 서버가 허용한 출처만 반영하고 본문까지 도착하면 멈춘다."""
        if not self.record_id or not self.parent().isVisible():
            return
        try:
            data = data_object(payload)
            primary = read_primary_material(data["primary_material"])
            pages = data["web_pages"]
            if not isinstance(pages, list) or any(
                not isinstance(row, dict) or type(row.get("context_id")) is not int
                or row["context_id"] != int(self.record_id) for row in pages
            ):
                return
            if primary and primary.kind == "web" and pages:
                page = read_browser(pages[0])
                has_body = pages[0].get("has_content") is True
                if not page.url or not any(row.get("url") == primary.value for row in pages):
                    return
                if (primary, page, has_body) != self.last_link:
                    self.last_link = (primary, page, has_body)
                    self.linked.emit(self.record_id, primary, page, payload)
                if has_body:
                    return
        except (ValueError, TypeError, KeyError):
            return
        if self.remaining and self.record_id:
            self.retry.start()

    def close(self):
        """목록 갱신·차단·연결 해제 전 기존 타이머와 요청을 함께 폐기한다."""
        self.record_id = None
        self.retry.stop()
        super().close()

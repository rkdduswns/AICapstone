"""작업에 등록된 파일과 웹 주소를 사용자가 선택했을 때만 연다."""

import json
import re
from html import escape
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from PySide6.QtCore import QFileInfo, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import QInputDialog, QMessageBox, QTextBrowser

from client.json_request import JsonRequest
from client.time_values import format_timestamp
from shared.browser_values import (
    article_query,
    article_viewer_without_id,
    is_legacy_article_viewer,
    normalize_http_url,
    read_browser,
)
from shared.protocol import DEFAULT_PORT
from shared.records import valid_primary_path

# 문서·미디어는 기본 앱으로 열고 실행 파일·바로가기 등은 폴더만 연다.
_VIEWABLE = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx",
    ".odt", ".ods", ".odp", ".txt", ".md", ".csv", ".rtf",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".mp3", ".wav", ".mp4", ".mov",
}


def local_material(path):
    """드라이브가 명시된 Windows 파일 경로만 사용하며 조회 중에는 디스크에 접근하지 않는다."""
    if not valid_primary_path(path):
        return None
    location = PureWindowsPath(path)
    return location if re.fullmatch("[A-Za-z]:", location.drive) else None


def file_action(path):
    """최근 기록의 버튼과 연결 자료 링크에 실제 동작을 표시한다."""
    return "파일 열기" if path.suffix.lower() in _VIEWABLE else "폴더 열기"


def open_local_material(parent, path):
    """클릭할 때 파일의 존재를 확인하고 알 수 없는 형식은 상위 폴더를 연다."""
    url = QUrl.fromLocalFile(path.as_posix())
    if not QFileInfo(url.toLocalFile()).isFile():
        QMessageBox.warning(parent, "파일 열기", "저장된 경로에서 파일을 찾을 수 없습니다.")
        return
    if path.suffix.lower() not in _VIEWABLE:
        url = QUrl.fromLocalFile(path.parent.as_posix())
    if not QDesktopServices.openUrl(url):
        QMessageBox.warning(parent, "파일 열기", "파일이나 폴더를 열 수 없습니다.")


class MaterialLinks(QTextBrowser):
    """현재 작업의 자료만 링크로 표시하고 HTML처럼 보이는 제목도 원문으로 보존한다."""

    body_requested = Signal(str, object, object)
    retry_requested = Signal()
    url_restored = Signal()

    def __init__(self, parent=None, *, port=DEFAULT_PORT):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.targets = {}
        self.body_targets = {}
        self.repair_targets = {}
        self.retry_target = None
        self.pending_repair = None
        self.repair_client = JsonRequest(port, self)
        self.repair_client.received.connect(self._repair_received)
        self.repair_client.failed.connect(self._repair_failed)
        self.document().contentsChanged.connect(self.targets.clear)
        self.document().contentsChanged.connect(self.body_targets.clear)
        self.document().contentsChanged.connect(self.repair_targets.clear)
        self.document().contentsChanged.connect(self._clear_retry)
        self.anchorClicked.connect(self._open)

    def _clear_retry(self):
        """기록을 바꾸거나 연결을 끊으면 앞 작업의 원본 선택 링크도 폐기한다."""
        self.retry_target = None

    def show_materials(self, record_id, original, documents=None, web_pages=(), *, primary=None,
                       detailed=False, refresh_failed=False, last_success=None):
        """대표 출처를 먼저 놓고, 같은 주소·경로의 수집 정보는 해당 자료 아래에 모은다."""
        self.clear()
        # 응답을 기다리는 중에는 경로만 보고 본문이 없다고 판단하지 않는다.
        loaded = documents is not None
        if not loaded:
            documents = ()
        if not isinstance(documents, (list, tuple)) or not isinstance(web_pages, (list, tuple)):
            raise ValueError("잘못된 자료 목록입니다.")
        for row in (*documents, *web_pages):
            if (not isinstance(row, dict) or type(row.get("context_id")) is not int
                    or str(row["context_id"]) != str(record_id)):
                raise ValueError("다른 작업의 자료입니다.")
        entries, targets, body_targets, repair_targets, urls = {}, {}, {}, {}, []

        def add(kind, value, heading, note=None):
            if not isinstance(value, str):
                raise ValueError("잘못된 자료 위치입니다.")
            label, url, path = value, None, None
            if kind == "file":
                key = (kind, PureWindowsPath(value))
                path = local_material(value)
                if path:
                    url = QUrl.fromLocalFile(path.as_posix())
                    if path.suffix.lower() not in _VIEWABLE:
                        label += " (폴더 열기)"
            else:
                try:
                    address = normalize_http_url(value)
                    key = (kind, address)
                    url = QUrl(address)
                    urls.append(address)
                except ValueError:
                    key, label = (kind, value), "열 수 없는 주소"
            if key not in entries:
                address_html = escape(label)
                if url is not None:
                    targets[url] = path
                    href = escape(bytes(url.toEncoded()).decode("ascii"))
                    address_html = f'<a href="{href}">{address_html}</a>'
                entries[key] = [escape(heading), address_html]
            elif heading != "원본 파일" and escape(heading) not in entries[key]:
                entries[key].append(escape(heading))
            if note and escape(note) not in entries[key]:
                entries[key].append(escape(note))
            return entries[key]

        if primary:
            add(primary.kind, primary.value, "연결 자료 1 · " + ("원본 파일" if primary.kind == "file" else "웹"))
        retry_target = None
        if original:
            status = None
            if refresh_failed:
                status = "본문 갱신 실패 · 검색과 AI 답변에서 제외"
                if last_success:
                    status += " · 마지막 성공 " + format_timestamp(last_success)
                status += " · 파일을 다시 선택해 주세요."
            elif loaded and not any(
                PureWindowsPath(doc.get("original_file_path") or doc["file_path"]) == PureWindowsPath(original)
                for doc in documents
            ):
                status = "경로만 저장됨"
            lines = add("file", original, "원본 파일", status)
            if refresh_failed and str(record_id).isascii() and str(record_id).isdecimal() and 0 < int(record_id) < 2**63:
                retry_target = QUrl(f"gangsearch://retry-document/{record_id}")
                lines.append(f'<a href="{retry_target.toString()}">원본 다시 읽기…</a>')
        for row in documents:
            path = row.get("original_file_path") or row["file_path"]
            note = "본문 저장됨"
            if detailed:
                note += " · " + format_timestamp(row["captured_at"])
            add("file", path, f"문서 · {row['file_name']}", note)
        for row in web_pages:
            browser = {"chrome": "Chrome", "edge": "Edge"}.get(row.get("browser"), "웹")
            lines = add("web", row["url"], f"{browser} · {row['page_title']}")
            show_time = detailed or row.get("has_content") is True
            captured = format_timestamp(row["captured_at"]) if show_time and row.get("captured_at") else ""
            status = ""
            if row.get("has_content") is False:
                status = "URL만 저장됨"
                source_id = row.get("id")
                if type(source_id) is int and 0 < source_id < 2**63 and is_legacy_article_viewer(row["url"]):
                    action = QUrl(f"gangsearch://repair-article/{row['context_id']}/{source_id}")
                    repair_targets[action] = (str(record_id), source_id, row["url"])
                    status += f' · <a href="{action.toString()}">기사 주소 복구</a>'
            elif row.get("has_content") is True:
                status = "저장된 본문 있음"
                source_id = row.get("id")
                if type(source_id) is int and 0 < source_id < 2**63:
                    try:
                        page = read_browser(row)
                    except ValueError:
                        page = None  # 옛 출처의 브라우저·주소가 불완전해도 다른 자료는 표시한다.
                    if page and page.url:
                        action = QUrl(f"gangsearch://web-content/{row['context_id']}/{source_id}")
                        body_targets[action] = (str(record_id), source_id, page)
                        status = f'<a href="{action.toString()}">저장 본문 보기</a>'
            # 같은 경로의 다른 페이지를 열 수도 있으므로 본문과 주소의 차이를 알린다.
            warning = "주소 일부를 저장하지 않아 원문과 다른 페이지가 열릴 수 있습니다."
            if row.get("url_reduced") is True and warning not in lines:
                lines.append(warning)
            note = " · ".join(value for value in (escape(captured), status) if value)
            if note and note not in lines:
                lines.append(note)
        self.setHtml("<br><br>".join("<br>".join(lines) for lines in entries.values()) or "연결된 자료가 없습니다.")
        self.targets.update(targets)
        self.body_targets.update(body_targets)
        self.repair_targets.update(repair_targets)
        self.retry_target = retry_target
        return tuple(dict.fromkeys(urls))

    def cancel_url_repair(self):
        self.pending_repair = None
        self.repair_client.close()

    def _repair_url(self, action):
        if self.pending_repair is not None:
            return
        target = self.repair_targets[action]
        record_id, source_id, expected = target
        value, accepted = QInputDialog.getText(self, "기사 주소 복구", "브라우저에서 복사한 원문 기사 주소를 붙여넣으세요.")
        if not accepted or self.repair_targets.get(action) != target:
            return
        try:
            supplied = value.strip()
            normalized = normalize_http_url(supplied)
            if article_viewer_without_id(normalized) != normalize_http_url(expected):
                raise ValueError
        except ValueError:
            QMessageBox.warning(self, "기사 주소 복구", "같은 사이트의 기사 번호(idxno)가 포함된 주소를 입력하세요.")
            return
        canonical = expected + "?" + article_query(urlsplit(normalized))
        self.pending_repair = (action, target, canonical)
        payload = {"source_id": source_id, "expected_url": expected, "corrected_url": supplied}
        self.repair_client.put(f"/records/{record_id}/browser-url", json.dumps(payload).encode("utf-8"))

    def _repair_received(self, payload):
        if self.pending_repair is None:
            return
        _, target, canonical = self.pending_repair
        try:
            body = json.loads(payload)
            if (not isinstance(body, dict) or body.get("ok") is not True or "error" not in body
                    or body["error"] is not None or body.get("data") != {
                        "record_id": target[0], "source_id": target[1], "url": canonical}):
                raise ValueError
        except (TypeError, ValueError):
            self._repair_failed("response", 0)
            return
        self.pending_repair = None
        self.url_restored.emit()

    def _repair_failed(self, reason, status):
        if self.pending_repair is None:
            return
        action, target, _ = self.pending_repair
        self.pending_repair = None
        if self.repair_targets.get(action) != target:
            return
        message = {
            403: "수집이 일시 정지되었거나 이 주소가 개인정보 설정에 의해 차단되었습니다.",
            404: "선택한 작업이나 자료를 찾을 수 없습니다.",
            409: "자료가 변경되었거나 이미 본문이 저장되어 있습니다. 연결 자료를 다시 확인하세요.",
            422: "같은 사이트의 기사 번호(idxno)가 포함된 원문 주소를 확인하세요.",
        }.get(status, "저장 결과를 확인할 수 없습니다. 연결 자료를 다시 확인하세요.")
        QMessageBox.warning(self, "기사 주소 복구", message)

    def _open(self, url):
        """선택이 바뀌거나 규칙이 갱신된 뒤에는 이전 화면의 링크를 열지 않는다."""
        if self.retry_target is not None and url == self.retry_target:
            self.retry_requested.emit()
            return
        if url in self.repair_targets:
            self._repair_url(url)
            return
        if url in self.body_targets:
            self.body_requested.emit(*self.body_targets[url])
            return
        if url not in self.targets:
            return
        path = self.targets[url]
        if path is not None:
            open_local_material(self, path)
        elif not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "URL 열기", "기본 브라우저에서 주소를 열 수 없습니다.")

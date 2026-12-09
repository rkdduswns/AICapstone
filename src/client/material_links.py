"""작업에 등록된 파일과 웹 주소를 사용자가 선택했을 때만 연다."""

import re
from html import escape
from pathlib import PureWindowsPath

from PySide6.QtCore import QFileInfo, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import QMessageBox, QTextBrowser

from client.time_values import format_timestamp
from shared.browser_values import normalize_http_url, read_browser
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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.targets = {}
        self.body_targets = {}
        self.document().contentsChanged.connect(self.targets.clear)
        self.document().contentsChanged.connect(self.body_targets.clear)
        self.anchorClicked.connect(self._open)

    def show_materials(self, record_id, original, documents=(), web_pages=(), *, primary=None, detailed=False):
        """대표 출처를 먼저 놓고, 같은 주소·경로의 수집 정보는 해당 자료 아래에 모은다."""
        self.clear()
        if not isinstance(documents, (list, tuple)) or not isinstance(web_pages, (list, tuple)):
            raise ValueError("잘못된 자료 목록입니다.")
        for row in (*documents, *web_pages):
            if (not isinstance(row, dict) or type(row.get("context_id")) is not int
                    or str(row["context_id"]) != str(record_id)):
                raise ValueError("다른 작업의 자료입니다.")
        entries, targets, body_targets, urls = {}, {}, {}, []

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
        if original:
            add("file", original, "원본 파일")
        for row in documents:
            path = row.get("original_file_path") or row["file_path"]
            note = format_timestamp(row["captured_at"]) if detailed else None
            add("file", path, f"문서 · {row['file_name']}", note)
        for row in web_pages:
            browser = {"chrome": "Chrome", "edge": "Edge"}.get(row.get("browser"), "웹")
            lines = add("web", row["url"], f"{browser} · {row['page_title']}")
            show_time = detailed or row.get("has_content") is True
            captured = format_timestamp(row["captured_at"]) if show_time and row.get("captured_at") else ""
            status = ""
            if row.get("has_content") is False:
                status = "본문 미수집"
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
            note = " · ".join(value for value in (escape(captured), status) if value)
            if note and note not in lines:
                lines.append(note)
        self.setHtml("<br><br>".join("<br>".join(lines) for lines in entries.values()) or "연결된 자료가 없습니다.")
        self.targets.update(targets)
        self.body_targets.update(body_targets)
        return tuple(dict.fromkeys(urls))

    def _open(self, url):
        """선택이 바뀌거나 규칙이 갱신된 뒤에는 이전 화면의 링크를 열지 않는다."""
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

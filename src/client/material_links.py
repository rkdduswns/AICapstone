"""작업에 등록된 파일과 웹 주소를 사용자가 선택했을 때만 연다."""

import re
from html import escape
from pathlib import PureWindowsPath

from PySide6.QtCore import QFileInfo, QUrl
from PySide6.QtGui import QDesktopServices, QTextOption
from PySide6.QtWidgets import QMessageBox, QTextBrowser

from client.time_values import format_timestamp
from shared.browser_values import normalize_http_url

# 문서·미디어는 기본 앱으로 열고 실행 파일·바로가기 등은 폴더만 연다.
_VIEWABLE = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx",
    ".odt", ".ods", ".odp", ".txt", ".md", ".csv", ".rtf",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".mp3", ".wav", ".mp4", ".mov",
}


def local_material(path):
    """드라이브가 명시된 Windows 파일 경로만 사용하며 조회 중에는 디스크에 접근하지 않는다."""
    if not isinstance(path, str) or not path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        return None
    location = PureWindowsPath(path)
    if not re.fullmatch("[A-Za-z]:", location.drive) or not location.is_absolute() or not location.name:
        return None
    for part in location.parts[1:]:
        if (part == ".." or part.endswith((" ", ".")) or any(c in '<>:"|?*' for c in part)
                or PureWindowsPath(part).is_reserved()):
            return None
    return location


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

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.targets = {}
        self.document().contentsChanged.connect(self.targets.clear)
        self.anchorClicked.connect(self._open)

    def show_materials(self, record_id, original, documents=(), web_pages=(), *, detailed=False):
        """작업 ID를 대조한 뒤 원본 파일부터 표시하고 차단 메뉴에도 같은 URL 집합을 돌려준다."""
        self.clear()
        if not isinstance(documents, (list, tuple)) or not isinstance(web_pages, (list, tuple)):
            raise ValueError("잘못된 자료 목록입니다.")
        for row in (*documents, *web_pages):
            if (not isinstance(row, dict) or type(row.get("context_id")) is not int
                    or str(row["context_id"]) != str(record_id)):
                raise ValueError("다른 작업의 자료입니다.")
        targets, urls, lines = {}, [], []

        def link(url, label, path=None):
            targets[url] = path
            address = escape(bytes(url.toEncoded()).decode("ascii"))
            return f'<a href="{address}">{escape(label)}</a>'

        def file_link(value):
            if not isinstance(value, str):
                raise ValueError("잘못된 파일 경로입니다.")
            path = local_material(value)
            if path is None:
                return escape(value)
            label = value if path.suffix.lower() in _VIEWABLE else f"{value} (폴더 열기)"
            return link(QUrl.fromLocalFile(path.as_posix()), label, path)

        if original:
            lines.append("원본 파일 · " + file_link(original))
        for row in documents:
            path = row.get("original_file_path") or row["file_path"]
            entry = escape(f"문서 · {row['file_name']}") + "<br>" + file_link(path)
            if detailed:
                entry += "<br>" + escape(format_timestamp(row["captured_at"]))
            lines.append(entry)
        for row in web_pages:
            if not isinstance(row.get("url"), str):
                raise ValueError("잘못된 웹 주소입니다.")
            # 구형 자료에 열 수 없는 주소가 있어도 같은 작업의 유효한 파일과 링크는 유지한다.
            try:
                address = normalize_http_url(row["url"])
            except ValueError:
                address_html = "열 수 없는 주소"
            else:
                urls.append(address)
                address_html = link(QUrl(address), row["url"])
            browser = {"chrome": "Chrome", "edge": "Edge"}.get(row.get("browser"), "웹")
            entry = escape(f"{browser} · {row['page_title']}") + "<br>" + address_html
            if detailed:
                body = "저장된 본문 있음" if row["has_content"] else "저장된 본문 없음"
                entry += "<br>" + escape(f"{format_timestamp(row['captured_at'])} · {body}")
            lines.append(entry)

        self.setHtml("<br><br>".join(lines) or "연결된 자료가 없습니다.")
        self.targets.update(targets)
        return tuple(dict.fromkeys(urls))

    def _open(self, url):
        """선택이 바뀌거나 규칙이 갱신된 뒤에는 이전 화면의 링크를 열지 않는다."""
        if url not in self.targets:
            return
        path = self.targets[url]
        if path is not None:
            open_local_material(self, path)
        elif not QDesktopServices.openUrl(url):
            QMessageBox.warning(self, "URL 열기", "기본 브라우저에서 주소를 열 수 없습니다.")

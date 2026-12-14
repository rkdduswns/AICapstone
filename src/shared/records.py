"""Phase 4 저장 기록 조회 계약. DB 형식과 저장 로직은 Backend에서 결정한다."""

import ntpath
import re
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal

from shared.browser import BrowserPage
from shared.document import LocalDocument
from shared.protocol import API_VERSION, SERVICE_NAME

RECENT_RECORDS_PATH = "/records/recent"
RECENT_RECORDS_LIMIT = 20


def reserved_windows_path(value: str | PureWindowsPath) -> bool:
    """플랫폼과 관계없이 Windows 예약 이름을 검사하고 Python 3.11·3.12도 지원한다."""
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(value)
    return PureWindowsPath(value).is_reserved()


def valid_primary_path(value: object) -> bool:
    """저장된 절대 파일 경로의 형식만 확인한다. 파일 시스템이나 UNC 서버에는 접근하지 않는다."""
    if (not isinstance(value, str) or not value or value.replace("/", "\\").split("\\")[-1] in ("", ".", "..")
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        return False
    path = PureWindowsPath(value)
    if path.is_absolute():
        if (not path.name or value.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\"))
                or not (re.fullmatch("[A-Za-z]:", path.drive) or path.drive.startswith("\\\\"))):
            return False
        parts = path.parts[1:]
        if path.drive.startswith("\\\\"):
            parts = tuple(path.drive[2:].split("\\")) + parts
        return all(part not in (".", "..") and not part.endswith((" ", "."))
                   and not any(c in '<>:"|?*' for c in part) and not reserved_windows_path(part)
                   for part in parts)
    # POSIX 환경에서 기록된 파일은 경로를 표시하고 Windows용 실행기로 넘기지 않는다.
    posix = PurePosixPath(value)
    return (posix.is_absolute() and not value.startswith("//") and bool(posix.name)
            and ".." not in posix.parts and not value.endswith("/."))


@dataclass(frozen=True)
class PrimaryMaterial:
    """해당 작업에서 첫 번째로 표시할 원본 파일 또는 웹 주소."""
    kind: Literal["file", "web"]
    value: str


@dataclass(frozen=True)
class ContextRecord:
    """안정적인 기록 ID와 출처 맥락을 유지하는 저장 기록의 조회용 구조."""

    id: str
    application: str
    process_name: str
    window_title: str
    started_at: str
    last_active_at: str
    active_duration_ms: int
    foreground_count: int
    # 기존 응답의 필드 생략/null은 브라우저 출처 없음이다. 창 제목에서 URL을 추정하지 않는다.
    browser: BrowserPage | None = None
    # 생략/null은 문서 출처 없음이다. 창 제목에서 경로를 추정하지 않는다.
    document: LocalDocument | None = None
    original_file_path: str | None = None
    primary_material: PrimaryMaterial | None = None


@dataclass(frozen=True)
class RecentRecords:
    """마지막 활성 시각 기준으로 최근 20건 이하를 반환한다."""

    records: list[ContextRecord]
    service: str = SERVICE_NAME
    api_version: int = API_VERSION


@dataclass(frozen=True)
class RecentRecordsResponse:
    """현재 상태 API와 동일한 성공 envelope를 사용하는 기록 응답."""

    data: RecentRecords
    ok: Literal[True] = True
    error: None = None

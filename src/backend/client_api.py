"""기존 데스크톱 Client 계약과 실제 추적기·SQLite 저장소를 연결한다."""

from dataclasses import asdict
from pathlib import PureWindowsPath
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from starlette.exceptions import HTTPException

from backend.privacy_settings import normalize_blocked_processes, read_blocked_urls
from shared.browser import UrlBlockRule
from shared.browser_values import article_viewer_without_id, normalize_http_url, url_rules_etag
from shared.clipboard import (
    CLIPBOARD_ENTRIES_LIMIT,
    RECORD_CLIPBOARD_PATH,
    ClipboardEntry,
    RecordClipboard,
    RecordClipboardResponse,
)
from shared.privacy import (
    BLOCKED_PROCESSES_PATH,
    BLOCKED_URLS_PATH,
    CLIPBOARD_SETTING_PATH,
    PAUSED_PATH,
    PRIVACY_PATH,
    PrivacyResponse,
    PrivacySettings,
    PrivacyState,
    RecordingStatus,
)
from shared.records import reserved_windows_path


class BrowserUrlCorrection(BaseModel):
    """선택한 작업·출처의 기존 주소와 사용자가 확인한 원문 주소."""

    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: int = Field(ge=1, le=2**63 - 1)
    expected_url: str = Field(min_length=1, max_length=4096)
    corrected_url: str = Field(min_length=1, max_length=4096)


class BrowserRecovery(BaseModel):
    """사용자가 확인한 이전 방문 자료의 주소와 본문 유무까지 대조한다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: int = Field(ge=1, le=2**63 - 1)
    expected_url: str = Field(min_length=1, max_length=4096, serialization_alias="url")
    has_content: bool


class PausedRequest(BaseModel):
    """문자열/숫자를 bool로 강제 변환하거나 다른 설정을 함께 쓰지 않는다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


class ClipboardSettingRequest(BaseModel):
    """수집 사용 여부만 변경하여 프로그램 차단과 일시정지를 보존한다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    clipboard_enabled: bool


class BlockedUrlsRequest(BaseModel):
    """차단 URL 규칙을 엄격하게 검증하고 중복·비정규 입력을 정리한다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    blocked_urls: list[UrlBlockRule]

    @field_validator("blocked_urls", mode="before")
    @classmethod
    def normalize(cls, rules: object) -> list[UrlBlockRule]:
        """JSON 규칙 객체를 정규형으로 바꾼 뒤 UI와 같은 검증을 적용한다."""
        return read_blocked_urls(rules)


class BlockedProcessesRequest(BaseModel):
    """실행 파일 이름만 정규화하며 경로나 패턴을 차단 규칙으로 해석하지 않는다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    blocked_processes: list[str]

    @field_validator("blocked_processes")
    @classmethod
    def normalize(cls, names: list[str]) -> list[str]:
        """Client와 같은 정규형을 반환하고 최대 개수와 잘못된 문자를 검사한다."""
        return normalize_blocked_processes(names)


async def desktop_request(request: Request) -> None:
    """브라우저에서 보낸 요청을 거부하고 데스크톱의 변경 요청은 JSON으로만 받는다."""
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if (request.headers.get("origin") is not None or request.headers.get("x-contexttrace-client") != "desktop"
            or (request.method != "GET" and content_type != "application/json")):
        raise HTTPException(403)


def install_client_routes(app: FastAPI) -> None:
    """별도 가상 응답 없이 실제 Backend 상태와 저장 내용을 Client 규격으로 반환한다."""
    def state() -> dict:
        """설정과 같은 정책으로 현재 창을 판정하고 적용된 URL 규칙을 함께 반환한다."""
        policy = app.state.browser_privacy_policy
        activity = app.state.activity_tracker.get_current_activity()
        reason = {
            "self_excluded": "self_excluded", "collecting": "allowed", "paused": "paused", "blocked": "blocked_program",
            "no_active_window": "no_active_window", "unsupported": "unsupported", "error": "error",
        }[activity.collection_status]
        if app.state.activity_tracker.pending_browser_id:
            # 주소 확인 전에는 제목이 보이지 않고 작업도 저장되지 않는다.
            reason = "blocked_url"
        return asdict(PrivacyResponse(PrivacyState(
            PrivacySettings(policy.collection_paused, sorted(policy.blocked_applications),
                            app.state.clipboard_enabled, list(policy.blocked_urls)),
            RecordingStatus(reason == "allowed", reason),
        )))

    def browser_recovery(record_id: int, confirmation: BrowserRecovery | None = None):
        """같은 창 제목만으로는 방문을 확정할 수 없어 명시적으로 확인한 자료만 연결한다."""
        if not 0 < record_id < 2**63:
            raise HTTPException(422)
        tracker = app.state.activity_tracker
        try:
            candidate = tracker.store.browser_recovery(
                record_id, tracker.privacy_policy,
                confirmation.model_dump(by_alias=True) if confirmation else None,
            )
        except LookupError:
            raise HTTPException(404) from None
        if confirmation and candidate is None:
            raise HTTPException(409)
        data = {"linked": True} if confirmation else {"candidate": candidate}
        return {"ok": True, "error": None, "data": data}

    @app.get("/records/{record_id}/browser-recovery", dependencies=[Depends(desktop_request)])
    async def previous_browser_source(record_id: int):
        """후보를 미리 볼 때는 저장된 이전 본문이나 창 제목을 전송하지 않는다."""
        return browser_recovery(record_id)

    @app.put("/records/{record_id}/browser-recovery", dependencies=[Depends(desktop_request)])
    async def link_previous_browser_source(record_id: int, payload: BrowserRecovery):
        """사용자가 미리 본 주소와 연결 범위가 달라지면 다시 선택하도록 한다."""
        return browser_recovery(record_id, payload)

    @app.put("/records/{record_id}/browser-url", dependencies=[Depends(desktop_request)])
    async def restore_browser_url(record_id: int, payload: BrowserUrlCorrection):
        """사용자가 고른 과거 작업 한 건에 기존 뷰어가 잃어버린 공개 기사 번호만 복원한다."""
        if not 0 < record_id <= 2**63 - 1:
            raise HTTPException(422)
        store = app.state.activity_tracker.store
        policy = app.state.browser_privacy_policy
        record = store.get_record(record_id)
        source = store.get_record_browser(record_id, payload.source_id)
        if record is None or source is None:
            raise HTTPException(404)
        if (policy.collection_paused or policy.is_blocked(record.application, record.process_name)
                or any(policy.contains_sensitive_data(text) for text in (
                    source.page_title, record.window_title, unquote(payload.corrected_url),
                    unquote(payload.expected_url)))):
            raise HTTPException(403)
        try:
            normalize_http_url(payload.corrected_url)  # 인증 정보 또는 모호한 주소는 교정에도 사용하지 않는다.
            url = policy.sanitize_browser_url(payload.corrected_url)
        except ValueError as exc:
            raise HTTPException(422) from exc
        if article_viewer_without_id(url) != payload.expected_url:
            raise HTTPException(422)
        if any(policy.is_blocked_url(value) for value in (source.url, payload.expected_url, payload.corrected_url, url)):
            raise HTTPException(403)
        if not store.restore_browser_url(record_id, source.id, payload.expected_url, url):
            raise HTTPException(409)
        return {"ok": True, "data": {"record_id": str(record_id), "source_id": source.id, "url": url},
                "error": None}

    @app.put("/records/{record_id}/original-file", dependencies=[Depends(desktop_request)])
    async def designate_original(record_id: int, payload: dict):
        """파일 선택기의 경로만 저장하며 HTTP로 받은 경로를 열지 않는다."""
        path = payload.get("file_path")
        if not isinstance(path, str) or not 0 < len(path) <= 8192:
            raise HTTPException(422)
        location = PureWindowsPath(path)
        if (not location.is_absolute() or not location.name or reserved_windows_path(location)
                or path.replace("/", chr(92)).startswith((r"\\?", r"\\."))
                or any(ord(c) < 32 for c in path)
                or any(part == ".." or part.endswith((".", " ")) or any(c in '<>:"|?*' for c in part)
                       for part in location.parts[1:])):
            raise HTTPException(422)
        tracker = app.state.activity_tracker
        record = tracker.store.get_record(record_id) if 0 < record_id < 2**63 else None
        if record is None:
            raise HTTPException(404)
        policy = tracker.privacy_policy
        if (policy.collection_paused or policy.contains_sensitive_data(path)
                or policy.is_blocked(record.application, record.process_name)):
            raise HTTPException(403)
        previous = payload.get("previous")
        if "previous" not in payload or previous is not None and not isinstance(previous, str):
            raise HTTPException(422)
        if location.suffix.lower() in {".pdf", ".docx"}:
            raise HTTPException(422, detail="Document bytes required")
        try:
            _, obsolete = tracker.store.replace_original(record_id, previous, path)
        except ValueError:
            raise HTTPException(409, detail="Original path changed or missing")
        app.state.remove_managed_document_files(obsolete)
        return {"ok": True}

    @app.get(PRIVACY_PATH)
    async def privacy_state():
        """현재 설정과 서버가 확인한 기록 가능 상태를 한 응답으로 제공한다."""
        return state()

    @app.put(PAUSED_PATH, dependencies=[Depends(desktop_request)])
    async def change_paused(payload: PausedRequest):
        """커밋된 목표값을 적용하며 중복 요청을 토글 명령으로 해석하지 않는다."""
        app.state.update_privacy_settings({"paused": payload.paused})
        return state()

    @app.put(BLOCKED_PROCESSES_PATH, dependencies=[Depends(desktop_request)])
    async def change_processes(payload: BlockedProcessesRequest):
        """차단 목록만 지속 저장하고 다른 필드의 최신 저장 값을 함께 적용한다."""
        app.state.update_privacy_settings({"blocked_processes": payload.blocked_processes})
        return state()

    @app.put(CLIPBOARD_SETTING_PATH, dependencies=[Depends(desktop_request)])
    async def change_clipboard(payload: ClipboardSettingRequest):
        """사용 여부를 저장·적용하며 기존 복사 기록은 삭제하지 않는다."""
        app.state.update_privacy_settings({"clipboard_enabled": payload.clipboard_enabled})
        return state()

    @app.put(BLOCKED_URLS_PATH, dependencies=[Depends(desktop_request)])
    async def change_blocked_urls(payload: BlockedUrlsRequest, request: Request):
        """조건부 변경은 클라이언트가 읽은 URL 규칙이 현재 값과 같을 때만 적용한다."""
        expected = request.headers.get("if-match")
        if expected is not None and expected != url_rules_etag(app.state.browser_privacy_policy.blocked_urls):
            raise HTTPException(412, detail="URL block rules changed")
        # 한 서버 이벤트 루프에서 태그 비교와 설정 저장 사이에 다른 쓰기가 끼어들지 않는다.
        app.state.update_privacy_settings({
            "blocked_urls": [asdict(rule) for rule in payload.blocked_urls],
        })
        return state()

    @app.get(RECORD_CLIPBOARD_PATH)
    async def record_clipboard(
        record_id: int = Query(ge=1, le=2**63 - 1),
        limit: int = Query(default=CLIPBOARD_ENTRIES_LIMIT, ge=1, le=CLIPBOARD_ENTRIES_LIMIT),
        cursor: int | None = Query(default=None, ge=1, le=2**63 - 1),
    ):
        """작업이 없으면 404, 연결된 항목이 없으면 빈 배열로 구분하고 초과 여부를 제공한다."""
        store = app.state.activity_tracker.store
        record = store.get_record(record_id)
        if record is None:
            raise HTTPException(404)
        entries = store.get_record_clipboard(record, limit + 1, cursor)
        has_more = len(entries) > limit
        return asdict(RecordClipboardResponse(RecordClipboard(
            str(record_id), [ClipboardEntry(str(row.id), row.captured_at, row.content)
                             for row in entries[:limit]], has_more,
            next_cursor=str(entries[limit - 1].id) if has_more else None,
        )))

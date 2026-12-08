"""기존 데스크톱 Client 계약과 실제 추적기·SQLite 저장소를 연결한다."""

from dataclasses import asdict
from pathlib import PureWindowsPath

from fastapi import Depends, FastAPI, Query, Request
from pydantic import BaseModel, ConfigDict, field_validator
from starlette.exceptions import HTTPException

from backend.privacy_settings import normalize_blocked_processes
from shared.browser import UrlBlockRule
from shared.browser_values import normalize_url_rules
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
        if not isinstance(rules, list):
            raise ValueError("URL 차단 규칙 목록이 올바르지 않습니다.")
        parsed = []
        for rule in rules:
            if isinstance(rule, UrlBlockRule):
                parsed.append(rule)
            elif isinstance(rule, dict) and set(rule) == {"kind", "value"}:
                parsed.append(UrlBlockRule(**rule))
            else:
                raise ValueError("URL 차단 규칙이 올바르지 않습니다.")
        return normalize_url_rules(parsed)


class BlockedProcessesRequest(BaseModel):
    """실행 파일 이름만 정규화하며 경로나 패턴을 차단 규칙으로 해석하지 않는다."""

    model_config = ConfigDict(extra="forbid", strict=True)
    blocked_processes: list[str]

    @field_validator("blocked_processes")
    @classmethod
    def normalize(cls, names: list[str]) -> list[str]:
        """Client와 같은 정규형을 반환하고 최대 개수와 잘못된 문자를 검사한다."""
        return normalize_blocked_processes(names)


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
        return asdict(PrivacyResponse(PrivacyState(
            PrivacySettings(policy.collection_paused, sorted(policy.blocked_applications),
                            app.state.clipboard_enabled, list(policy.blocked_urls)),
            RecordingStatus(reason == "allowed", reason),
        )))

    async def desktop_write(request: Request) -> None:
        """브라우저 Origin 요청과 전용 JSON 헤더 없는 설정 변경은 적용 전에 거부한다."""
        if (request.headers.get("origin") is not None
                or request.headers.get("x-contexttrace-client") != "desktop"
                or request.headers.get("content-type", "").split(";")[0].strip().lower()
                != "application/json"):
            raise HTTPException(403)

    @app.put("/records/{record_id}/original-file", dependencies=[Depends(desktop_write)])
    async def designate_original(record_id: int, payload: dict):
        """파일 선택기의 경로만 저장하며 HTTP로 받은 경로를 열지 않는다."""
        path = payload.get("file_path")
        if not isinstance(path, str) or not 0 < len(path) <= 8192:
            raise HTTPException(422)
        location = PureWindowsPath(path)
        if (not location.is_absolute() or not location.name or location.is_reserved()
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

    @app.put(PAUSED_PATH, dependencies=[Depends(desktop_write)])
    async def change_paused(payload: PausedRequest):
        """커밋된 목표값을 적용하며 중복 요청을 토글 명령으로 해석하지 않는다."""
        app.state.update_privacy_settings({"paused": payload.paused})
        return state()

    @app.put(BLOCKED_PROCESSES_PATH, dependencies=[Depends(desktop_write)])
    async def change_processes(payload: BlockedProcessesRequest):
        """차단 목록만 지속 저장하고 다른 필드의 최신 저장 값을 함께 적용한다."""
        app.state.update_privacy_settings({"blocked_processes": payload.blocked_processes})
        return state()

    @app.put(CLIPBOARD_SETTING_PATH, dependencies=[Depends(desktop_write)])
    async def change_clipboard(payload: ClipboardSettingRequest):
        """사용 여부를 저장·적용하며 기존 복사 기록은 삭제하지 않는다."""
        app.state.update_privacy_settings({"clipboard_enabled": payload.clipboard_enabled})
        return state()



    @app.put(BLOCKED_URLS_PATH, dependencies=[Depends(desktop_write)])
    async def change_blocked_urls(payload: BlockedUrlsRequest):
        """URL 차단 규칙만 지속 저장하고 실제 브라우저 수집 정책에 적용한다."""
        app.state.update_privacy_settings({
            "blocked_urls": [asdict(rule) for rule in payload.blocked_urls],
        })
        return state()

    @app.get(RECORD_CLIPBOARD_PATH)
    async def record_clipboard(
        record_id: int = Query(ge=1, le=2**63 - 1),
        limit: int = Query(default=CLIPBOARD_ENTRIES_LIMIT, ge=1, le=CLIPBOARD_ENTRIES_LIMIT),
    ):
        """작업이 없으면 404, 연결된 항목이 없으면 빈 배열로 구분하고 초과 여부를 제공한다."""
        store = app.state.activity_tracker.store
        record = store.get_record(record_id)
        if record is None:
            raise HTTPException(404)
        entries = store.get_record_clipboard(record, limit + 1)
        return asdict(RecordClipboardResponse(RecordClipboard(
            str(record_id), [ClipboardEntry(str(row.id), row.captured_at, row.content)
                             for row in entries[:limit]], len(entries) > limit,
        )))

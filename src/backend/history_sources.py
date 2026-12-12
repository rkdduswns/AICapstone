"""실제 작업 ID를 기준으로 출처를 투영하고 현재 브라우저에만 새 출처를 연결한다."""

import hmac
import secrets
from dataclasses import asdict
from urllib.parse import urlsplit

from fastapi import FastAPI, Query
from starlette.exceptions import HTTPException

from backend.activity_store import ActivityStore
from backend.activity_tracker import MINIMUM_ACTIVE_SECONDS, ActivityTracker
from shared.browser import BrowserPage
from shared.browser_values import article_viewer_without_id
from shared.document import (
    MAX_DOCUMENT_CONTENT_LENGTH,
    RECORD_DOCUMENT_CONTENT_PATH,
    DocumentContent,
    RecordDocumentContent,
    RecordDocumentContentResponse,
    read_document,
)
from shared.records import ContextRecord, PrimaryMaterial
from shared.web_content import (
    MAX_WEB_CONTENT_LENGTH,
    RECORD_WEB_CONTENT_PATH,
    RecordWebContent,
    RecordWebContentResponse,
    WebContent,
)


def context_record(store: ActivityStore, record, privacy_policy, primary_material: PrimaryMaterial | None) -> ContextRecord:
    """실제 작업에 연결된 최신 본문 출처와 첫 연결 자료를 구분한다."""
    blocked = privacy_policy.is_blocked(record.application, record.process_name)
    page = None if blocked else store.get_record_browser(record.id)
    browser = None
    if page:
        safe_url = privacy_policy.visible_browser_url(page.browser, page.url)
        if safe_url:
            browser = BrowserPage(page.browser, privacy_policy.sanitize_title(page.page_title), safe_url)
    document = None
    linked_document = None if blocked else store.get_record_document(record.id)
    if linked_document and not privacy_policy.contains_sensitive_data(linked_document.file_path):
        try:
            document = read_document({"file_path": linked_document.file_path, "file_type": linked_document.file_type[1:]})
        except ValueError:
            # 구형 문서 행의 잘못된 경로가 이 작업과 나머지 최근 기록까지 가리지 않도록 한다.
            document = None
    return ContextRecord(
        str(record.id), record.application, record.process_name, record.window_title,
        record.started_at, record.ended_at, record.active_duration_ms, 1,
        browser, document, None if blocked else privacy_policy.visible_original_path(record.original_file_path),
        primary_material=primary_material,
    )


def active_browser(tracker: ActivityTracker, browser: str):
    """탭이 전경으로 돌아온 순간부터 브라우저의 실제 Windows 창을 관측한다."""
    activity = tracker.get_current_activity()
    expected_process = {"chrome": "chrome.exe", "edge": "msedge.exe"}[browser]
    if (activity.collection_status != "collecting" or activity.window is None
            or activity.window.process_name.casefold() != expected_process):
        raise HTTPException(409, detail="Active browser activity changed")
    return activity


def require_browser_activity(tracker: ActivityTracker, record_id: int, browser: str):
    """출처·본문 저장 시에는 최초 관측에 더해 활성 작업 ID까지 일치해야 한다."""
    activity = active_browser(tracker, browser)
    if activity.record_id != str(record_id):
        raise HTTPException(409, detail="Active browser activity changed")
    return activity


_PAGE_KEY = secrets.token_bytes(32)


def _private_page_key(raw_url: str, safe_url: str) -> bytes:
    """정제 후 사라진 위치만 현재 방문에서 비교한다. 원문과 비교값 모두 DB에 쓰지 않는다."""
    if urlsplit(safe_url).query:
        # 공개 ID로 페이지를 구분할 수 있으면 추적 인자와 재생 위치는 무시한다.
        return b""
    parts = urlsplit(raw_url)
    fields = []
    for item in parts.query.split("&"):
        key = item.partition("=")[0].casefold()
        if item and not key.startswith("utm_") and key not in {"gclid", "fbclid", "msclkid"}:
            fields.append(item)
    if not fields and not parts.fragment:
        return b""
    # 짧은 검색어도 사전 대조로 복구되지 않도록 프로세스 수명의 임의 키를 쓴다.
    selector = "&".join(fields) + "#" + parts.fragment
    return hmac.digest(_PAGE_KEY, selector.encode("utf-8"), "sha256")


def save_linked_browser(tracker: ActivityTracker, record_id: int, browser: str,
                        url: str, title: str, captured_at: str, visit_id: str | None = None,
                        *, raw_url: str) -> tuple[int, int]:
    """같은 URL 재전송은 재사용하고 같은 제목의 URL 이동도 별도 작업 이력으로 보존한다."""
    require_browser_activity(tracker, record_id, browser)
    boundary = tracker.take_browser_visit(record_id, visit_id) if visit_id else None
    store = tracker.store
    previous = store.get_record_browser(record_id)
    page_key = _private_page_key(raw_url, url)
    # 같은 탭의 본문 갱신은 허용하지만, 정제된 주소가 같다는 이유로 다른 페이지에 덮어쓰지 않는다.
    if previous and ((previous.browser, previous.url) != (browser, url)
                     or tracker.active_browser_page != (previous.id, page_key)):
        if (
            previous.browser == browser and previous.url == article_viewer_without_id(url)
            and previous.page_title == title and "[REDACTED]" not in title
            and store.restore_browser_url(
                record_id, previous.id, previous.url, url, active_title=title, captured_at=captured_at
            )
        ):
            tracker.active_browser_page = (previous.id, page_key)
            return previous.id, record_id
        activity = tracker.restart_browser_visit(record_id, boundary, approved_title=title)
        if activity is None or activity.timing is None:
            raise HTTPException(409, detail="Active browser activity changed")
        if activity.record_id is None:
            # 같은 탭의 새 방문만 재시도할 수 있도록 시작 시각을 식별자로 돌려준다.
            remaining = max(1, MINIMUM_ACTIVE_SECONDS * 1000 - activity.timing.active_duration_ms)
            raise HTTPException(409, detail="Browser visit is pending", headers={
                "Retry-After": str((remaining + 999) // 1000),
                "X-ContextTrace-Visit-Start": activity.timing.started_at,
                "X-ContextTrace-Visit-Remaining-Ms": str(remaining),
            })
        record_id = int(activity.record_id)
        require_browser_activity(tracker, record_id, browser)
    elif previous and previous.page_title == title:
        return previous.id, record_id
    source_id = store.save_browser_source_record(
        browser, url, title, captured_at, record_id, url_reduced=bool(page_key),
    )
    tracker.active_browser_page = (source_id, page_key)
    return source_id, record_id


def install_source_routes(app: FastAPI) -> None:
    """기존 Client의 작업별 저장 본문 조회 계약을 실제 SQLite 출처 연결에 적용한다."""
    def store_and_record(record_id: int):
        """존재하지 않는 작업과 본문이 아직 없는 작업을 구분한다."""
        store = app.state.activity_tracker.store
        record = store.get_record(record_id)
        if record is None:
            raise HTTPException(404)
        if app.state.browser_privacy_policy.is_blocked(record.application, record.process_name):
            raise HTTPException(403)
        return store

    @app.get(RECORD_WEB_CONTENT_PATH)
    async def web_content(
        record_id: int = Query(ge=1, le=2**63 - 1),
        source_id: int | None = Query(default=None, ge=1, le=2**63 - 1),
    ):
        """연결 자료에서 고른 출처의 본문을 반환한다. 출처를 생략하면 최신 자료를 조회한다."""
        store = store_and_record(record_id)
        page = store.get_record_browser(record_id, source_id)
        if source_id is not None and page is None:
            raise HTTPException(404)
        policy = app.state.browser_privacy_policy
        safe_url = policy.visible_browser_url(page.browser, page.url) if page else None
        if page is not None and safe_url is None:
            raise HTTPException(403)
        body = store.get_browser_content_record(page.id) if page else None
        content = WebContent(
            BrowserPage(page.browser, policy.sanitize_title(page.page_title), safe_url), body.captured_at,
            body.content_text[:MAX_WEB_CONTENT_LENGTH],
            store.browser_content_truncated(page.id) or len(body.content_text) > MAX_WEB_CONTENT_LENGTH,
        ) if body else None
        response = asdict(RecordWebContentResponse(RecordWebContent(str(record_id), content, source_id=source_id)))
        if source_id is None:
            del response["data"]["source_id"]
        return response

    @app.get(RECORD_DOCUMENT_CONTENT_PATH)
    async def document_content(record_id: int = Query(ge=1, le=2**63 - 1)):
        """원본 파일을 다시 열지 않고 연결 당시의 경로·시각·저장 본문을 반환한다."""
        store = store_and_record(record_id)
        failure = store.document_refresh_status(record_id)
        # 원본 추출이 실패한 작업에서 다른 연결 문서를 최신 원본으로 잘못 표시하지 않는다.
        row = None if failure else store.get_record_document(record_id)
        content = None
        if row:
            if app.state.browser_privacy_policy.contains_sensitive_data(row.file_path):
                raise HTTPException(403)
            document = read_document({"file_path": row.file_path, "file_type": row.file_type[1:]})
            content = DocumentContent(document, row.captured_at,
                                      row.extracted_text[:MAX_DOCUMENT_CONTENT_LENGTH],
                                      len(row.extracted_text) > MAX_DOCUMENT_CONTENT_LENGTH)
        response = asdict(RecordDocumentContentResponse(RecordDocumentContent(str(record_id), content)))
        response["data"].update(failure)
        return response

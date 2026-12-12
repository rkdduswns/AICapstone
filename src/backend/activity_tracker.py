
"""같은 활성 창을 2초 이상 관측하면 작업 ID를 만들고 머문 시간을 갱신한다."""

import hashlib
import logging
import secrets
import sys
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable

from backend.privacy import PrivacyPolicy
from shared.activity import (
    ActiveWindow,
    ActivityRecord,
    ActivityTiming,
    CollectionStatus,
    CurrentActivity,
)

logger = logging.getLogger(__name__)

MINIMUM_ACTIVE_SECONDS = 2
PENDING_BROWSER_TITLE = "URL 차단 규칙 확인 전 · 제목 비공개"


@dataclass(frozen=True)
class BrowserVisit:
    """확장이 전경 탭을 확인한 시점만 기록한다. 주소나 본문은 담지 않는다."""

    visit_id: str
    record_id: int | None
    tick: float
    started_at: str


class ActivityTracker:
    """최초 관측 시각과 마지막으로 확인한 원본 경로를 작업 단위로 관리한다."""

    def __init__(
        self,
        detector: object | None = None,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] | None = None,
        store: object | None = None,
        privacy_policy: PrivacyPolicy | None = None,
    ) -> None:
        self._detector = detector
        self._clock = clock
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._store = store
        self._identity: tuple[int, int, str, str] | None = None
        self._window: ActiveWindow | None = None
        self._started_at: str | None = None
        self._start_tick: float | None = None
        self._record_id: int | None = None
        self._browser_visit: BrowserVisit | None = None
        # 창 전환 전후의 복사 이벤트와 주소 확인 응답을 다음 작업에 넘기지 않는다.
        self.activity_marker: object | None = None
        self.pending_browser_id: str | None = None
        self.active_browser_page: tuple[int, bytes] | None = None
        self._privacy_policy = privacy_policy or PrivacyPolicy()
        self._last_sample: CurrentActivity | None = None

    def configure(self, store=None, privacy_policy: PrivacyPolicy | None = None) -> None:
        """API·수집기가 동일한 저장소와 정책을 사용하도록 앱 시작 시 의존성을 연결한다."""
        if store is not None:
            self._store = store
        if privacy_policy is not None:
            self._privacy_policy = privacy_policy

    @property
    def privacy_policy(self) -> PrivacyPolicy:
        """주입된 추적기의 정책을 API에서도 공유하여 설정과 실제 판정이 어긋나지 않게 한다."""
        return self._privacy_policy

    @property
    def store(self):
        """필요할 때만 DB를 열고 모든 API에 같은 저장소 인스턴스를 제공한다."""
        return self._get_store()

    def finish(self) -> None:
        """종료 또는 설정 변경 경계까지 허용된 작업을 저장하고 다음 세션과 분리한다."""
        self._last_sample = None
        self._finish_current()

    def discard_deleted_record(self, record_id: int | None = None) -> None:
        """삭제된 행을 다음 폴링에서 갱신하거나 종료 시 다시 저장하지 않게 한다."""
        if record_id is None or (self._last_sample and self._last_sample.record_id == str(record_id)):
            self._last_sample = None
        if record_id is None or self._record_id == record_id:
            self._reset()

    def _get_detector(self) -> object | None:
        if self._detector is not None:
            return self._detector

        if sys.platform != "win32":
            return None

        from backend import window_detector

        self._detector = window_detector
        return self._detector

    def _get_store(self):
        if self._store is None:
            from backend.activity_store import ActivityStore

            self._store = ActivityStore()
        return self._store

    def _reset(self) -> None:
        self._identity = None
        self._window = None
        self._started_at = None
        self._start_tick = None
        self._record_id = None
        self._browser_visit = None
        self.activity_marker = None
        self.pending_browser_id = None
        self.active_browser_page = None

    def _finish_current(self, boundary: BrowserVisit | None = None) -> None:
        """현재 세션의 마지막 시각·누적 시간을 갱신한 뒤 추적 상태를 비운다."""
        try:
            # 다른 창이 관측된 순간에는 이전 창이 언제 사라졌는지 알 수 없다.
            # 같은 창에서 시간을 확인해 ID를 발급한 작업만 마지막으로 갱신한다.
            if self._record_id is not None:
                end_tick = boundary.tick if boundary else self._clock()
                ended_at = boundary.started_at if boundary else self._now().isoformat()
                duration_ms = max(0, int((end_tick - self._start_tick) * 1000))
                self._get_store().update_record(self._record_id, ended_at, duration_ms)
        except Exception as exc:
            logger.warning("Activity persistence failed (%s)", type(exc).__name__)
        finally:
            self._reset()

    def _begin(self, identity, window: ActiveWindow, tick: float, now: str) -> None:
        """이전 작업을 마치고 새 창의 실제 시작 시각만 메모리에 보관한다."""
        self._finish_current()
        self._identity, self._window = identity, window
        self._start_tick, self._started_at = tick, now
        self.activity_marker = object()
        if self._privacy_policy.requires_browser_confirmation(window.process_name):
            # 실제 URL을 승인하기 전에는 DB 행을 만들지 않고 이 창에만 유효한 표식을 쓴다.
            self._last_sample = None
            self._window = replace(window, window_title=PENDING_BROWSER_TITLE, original_file_path=None)
            self.pending_browser_id = secrets.token_hex(16)

    def confirm_browser(self, pending_id: str, approved_title: str) -> int | None:
        """URL 검사와 전경 재확인을 마친 탭만 확장 제목으로 저장한다. OS 제목은 쓰지 않는다."""
        window = self._window
        if (not pending_id or pending_id != self.pending_browser_id or window is None
                or self._start_tick is None or self._started_at is None or self._record_id is not None):
            return None
        elapsed = self._clock() - self._start_tick
        if elapsed < MINIMUM_ACTIVE_SECONDS:
            return None
        confirmed = replace(window, window_title=approved_title)
        self._persist(confirmed, self._started_at, self._now().isoformat(), int(elapsed * 1000))
        self._window = confirmed
        self.pending_browser_id = None
        return self._record_id

    def reject_browser(self, process: str, record_id: int | None, pending_id: str | None) -> None:
        """같은 제목의 차단 탭으로 넘어간 경우 앞 작업과의 연결도 끊는다. 늦은 응답은 무시한다."""
        if not self._window or self._window.process_name.casefold() != process:
            return
        if ((record_id is not None and record_id == self._record_id)
                or (pending_id is not None and pending_id == self.pending_browser_id)):
            self.finish()

    def observe_browser_visit(self) -> str:
        """현재 창에 한해 탭 전환 시각을 잠시 보관하고, 다음 전환 때 이전 표식을 폐기한다."""
        if self._window and self._privacy_policy.requires_browser_confirmation(self._window.process_name):
            # 같은 제목으로 차단 탭에 이동해도 앞 탭의 작업 ID와 승인 상태를 재사용하지 않는다.
            self._begin(self._identity, self._window, self._clock(), self._now().isoformat())
        self._browser_visit = BrowserVisit(
            secrets.token_hex(16), self._record_id, self._clock(), self._now().isoformat(),
        )
        return self._browser_visit.visit_id

    def take_browser_visit(self, record_id: int, visit_id: str | None) -> BrowserVisit | None:
        """첫 출처 요청에만 시간을 인정한다. 창·프로세스·제목 전환 시에는 이미 초기화된다."""
        visit = self._browser_visit
        if visit is None or visit.visit_id != visit_id:
            return None
        self._browser_visit = None
        if visit.record_id == record_id and 0 <= self._clock() - visit.tick <= 10:
            return visit
        return None

    def restart_browser_visit(self, record_id: int, boundary: BrowserVisit | None = None,
                              *, approved_title: str | None = None) -> CurrentActivity | None:
        """같은 제목의 URL 전환은 확장이 확인한 시각부터 세고 앞 작업과의 중복 시간을 뺀다."""
        if self._record_id != record_id:
            return None
        identity, window = self._identity, self._window
        self._last_sample = None
        self._finish_current(boundary)
        if boundary:
            self._begin(identity, window, boundary.tick, boundary.started_at)
        activity = self.get_current_activity()
        if self._identity == identity and approved_title and self.pending_browser_id:
            if self.confirm_browser(self.pending_browser_id, approved_title) is not None:
                activity = self.get_current_activity()
        return activity if identity == self._identity else None

    def _persist(self, window: ActiveWindow, started_at: str, ended_at: str,
                 duration_ms: int) -> None:
        """최소 관측 시간이 지나면 ID를 만들고 이후 샘플은 같은 행을 갱신한다."""
        store = self._get_store()
        if self._record_id is None:
            self._record_id = store.save_record(window, started_at, ended_at, duration_ms)
        else:
            store.update_record(self._record_id, ended_at, duration_ms)

    def _empty_activity(self, status: CollectionStatus) -> CurrentActivity:
        self.finish()
        return CurrentActivity(collection_status=status, window=None, timing=None)

    def get_current_activity(self) -> CurrentActivity:
        """현재 창·활성 시간을 저장하고 출처 연결에 사용할 실제 작업 ID를 반환한다."""
        try:
            # Privacy pause must be checked before touching the detector.
            if self._privacy_policy.collection_paused:
                return self._empty_activity("paused")

            detector = self._get_detector()
            if detector is None:
                return self._empty_activity("unsupported")

            handle = detector.get_active_window_handle()
            if handle is None or handle == 0:
                return self._empty_activity("no_active_window")

            # Identify the process before reading its window title.
            process_id = detector.get_process_id(handle)
            if process_id is None or process_id <= 0:
                return self._empty_activity("error")

            process_name = detector.get_process_name(process_id)
            if not process_name:
                return self._empty_activity("error")

            # 배포 EXE는 제목을 읽기 전에 제외한다. 소스 실행의 Qt 창은 별도 표식으로 구분한다.
            if process_name.casefold() in {"강써치.exe", "강써치-client.exe", "강써치-backend.exe"} or (
                getattr(detector, "is_gangsearch_window", lambda _: False)(handle)
            ):
                # 직전 샘플은 표시만 허용하며, 지난 작업의 ID나 수집 권한은 넘기지 않는다.
                self._finish_current()
                previous = self._last_sample
                return CurrentActivity("self_excluded", previous.window if previous else None,
                                       timing=previous.timing if previous else None)
            application = detector.normalize_app_name(process_name)

            # Never read the title of a blocked application.
            if self._privacy_policy.is_blocked(application, process_name):
                return self._empty_activity("blocked")

            title = detector.get_window_title(handle)
            if not title or not title.strip():
                return self._empty_activity("no_active_window")

            guarded = self._privacy_policy.requires_browser_confirmation(process_name)
            # URL 판정 전의 OS 제목은 창 변경 비교용 지문만 메모리에 남긴다.
            safe_title = PENDING_BROWSER_TITLE if guarded else self._privacy_policy.sanitize_title(title)
            window = ActiveWindow(application, process_name, process_id, safe_title)
            fingerprint = hashlib.sha256(title.encode("utf-8", "surrogatepass")).hexdigest() if guarded else safe_title
            identity = (handle, process_id, process_name, fingerprint)
            tick, now = self._clock(), self._now().isoformat()
            if identity != self._identity:
                self._begin(identity, window, tick, now)
            elapsed = max(0.0, tick - self._start_tick)

            if guarded:
                # 허용된 탭도 확장이 확인한 제목만 보여 주며 창 제목에서 경로를 추출하지 않는다.
                window = self._window
                if self._record_id is not None:
                    self._persist(window, self._started_at, now, int(elapsed * 1000))
            elif elapsed >= MINIMUM_ACTIVE_SECONDS:
                # 잠깐 나타난 창은 파일 경로를 찾거나 문서를 열지 않는다.
                path = None
                resolver = getattr(detector, "get_original_path", None)
                if resolver and not self._privacy_policy.contains_sensitive_data(title):
                    path = resolver(handle, process_name, title, self._privacy_policy)
                    if path and self._privacy_policy.contains_sensitive_data(path):
                        path = None
                window = replace(window, original_file_path=path)
                previous_path = self._window.original_file_path
                if previous_path and path and path != previous_path:
                    # 같은 창에서도 다른 원본을 확인하면 그때부터 다시 시간을 잰다.
                    self._begin(identity, window, tick, now)
                    window = replace(window, original_file_path=None)
                    elapsed = 0.0
                elif previous_path is None or path or self._record_id is not None:
                    # 같은 제목에서 원본 교체를 감지한 후보는 새 경로를 다시 확인해야 확정한다.
                    # 이미 확정한 작업에서 경로 조회가 일시적으로 실패해도 새 기록을 만들지 않는다.
                    if path and previous_path is None and self._record_id is not None:
                        self._get_store().fill_original_file(self._record_id, path)
                    if path or self._record_id is None:
                        self._window = window
                    self._persist(window, self._started_at, now, int(elapsed * 1000))

            activity = CurrentActivity(
                collection_status="collecting",
                window=window,
                timing=ActivityTiming(started_at=self._started_at, active_duration_ms=int(elapsed * 1000)),
                record_id=str(self._record_id) if self._record_id is not None else None,
            )
            if self._record_id is not None:
                self._last_sample = activity
            return activity
        except Exception:
            logger.exception("Failed to collect current activity")
            return self._empty_activity("error")

    def get_recent_records(self, limit: int = 50) -> list[ActivityRecord]:
        """Return persisted sessions, newest first."""
        return self._get_store().get_recent_records(limit)

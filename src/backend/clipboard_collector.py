
"""Privacy-aware, on-demand clipboard collection for Windows."""

import ctypes
import sys
from datetime import datetime, timezone
from typing import Callable

from backend.activity_tracker import ActivityTracker
from backend.privacy import PrivacyPolicy
from shared.activity import CurrentActivity
from shared.clipboard import MAX_CLIPBOARD_TEXT_LENGTH


class ClipboardCollector:
    """Collect a clipboard text snapshot when explicitly enabled."""

    def __init__(
        self,
        activity_tracker: ActivityTracker,
        store: object | None = None,
        privacy_policy: PrivacyPolicy | None = None,
        enabled: bool = False,
        clipboard_reader: Callable[[], str | None] | None = None,
        now: Callable[[], datetime] | None = None,
        clipboard_stamp: Callable[[], tuple[int, int]] | None = None,
    ) -> None:
        self._activity_tracker = activity_tracker
        self._store = store
        self._privacy_policy = privacy_policy or PrivacyPolicy()
        self._enabled = enabled
        self._clipboard_reader = (
            clipboard_reader or self._read_windows_clipboard
        )
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._stamp = clipboard_stamp or (
            self._windows_clipboard_stamp if clipboard_reader is None else None
        )
        self._last_sequence: int | None = None
        self._pending_read: tuple[tuple[int, int], str, str] | None = None
        self._last_content: tuple[str, str] | None = None
        self.reset_baseline()

    def set_enabled(self, enabled: bool) -> None:
        """설정 변경 전의 오래된 복사 내용을 새 작업의 이벤트로 저장하지 않는다."""
        if enabled != self._enabled:
            if enabled:
                # 켜기는 새 기준을 읽은 뒤 적용한다. 실패하면 꺼진 상태를 유지한다.
                self.reset_baseline()
            else:
                # 끄기는 OS 조회 실패와 무관하게 즉시 적용하고 다시 켤 때 새 기준을 읽는다.
                self._last_sequence = None
                self._last_content = None
                self._pending_read = None
            self._enabled = enabled

    def reset_baseline(self) -> None:
        """수집·정책 경계의 시퀀스를 기준으로 삼아 비활성 기간에 복사한 내용을 건너뛴다."""
        self._last_sequence = self._stamp()[0] if self._stamp is not None else None
        self._last_content = None
        self._pending_read = None

    @staticmethod
    def _windows_clipboard_stamp() -> tuple[int, int]:
        """텍스트를 읽지 않고 변경 번호와 소유 프로세스를 확인한다. 불명확하면 0이다."""
        if sys.platform != "win32":
            return (0, 0)
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetClipboardSequenceNumber.argtypes = []
        user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
        user32.GetClipboardOwner.argtypes = []
        user32.GetClipboardOwner.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        pid = wintypes.DWORD()
        owner = user32.GetClipboardOwner()
        if owner:
            user32.GetWindowThreadProcessId(owner, ctypes.byref(pid))
        return (int(user32.GetClipboardSequenceNumber()), int(pid.value))

    def _get_store(self):
        if self._store is None:
            # 주입된 추적기의 DB와 달라지면 작업과 복사 내용의 연결을 잃는다.
            self._store = self._activity_tracker.store
        return self._store

    @staticmethod
    def _read_windows_clipboard() -> str | None:
        """Read Unicode text from the Windows clipboard, if available."""
        if sys.platform != "win32":
            return None

        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL

        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalSize.restype = ctypes.c_size_t

        if not user32.OpenClipboard(None):
            return None

        handle = None
        pointer = None
        try:
            # CF_UNICODETEXT = 13
            handle = user32.GetClipboardData(13)
            if not handle:
                # Clipboard가 열렸지만 Unicode 텍스트 형식이 없는 경우는 재시도할 필요가 없다.
                return ""

            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                return None

            size_bytes = kernel32.GlobalSize(handle)
            if size_bytes < ctypes.sizeof(ctypes.c_wchar):
                return None
            # NUL 종료가 깨진 비정상 클립보드에서도 무제한 메모리를 읽지 않는다.
            char_count = min(
                size_bytes // ctypes.sizeof(ctypes.c_wchar),
                2 * MAX_CLIPBOARD_TEXT_LENGTH + 1,
            )
            # UTF-16의 한 문자는 두 코드 단위일 수 있다. 종단 없는 앞부분을 원문으로 저장하지 않는다.
            data, terminator, _ = ctypes.wstring_at(pointer, char_count).partition("\0")
            return data if terminator else ""
        finally:
            if pointer:
                kernel32.GlobalUnlock(handle)
            user32.CloseClipboard()

    def collect_once(self, activity: CurrentActivity | None = None) -> int | None:
        """허용된 작업의 새 복사 내용만 저장하고 ID를 반환한다. 건너뛰면 None이다."""
        if not self._enabled or self._privacy_policy.collection_paused:
            return None

        # 같은 폴링에서 감지한 스냅샷을 재사용해 다른 창의 시작 시각과 섞이지 않게 한다.
        activity = activity or self._activity_tracker.get_current_activity()
        if activity.collection_status != "collecting" or activity.record_id is None:
            # 2초 대기 중이거나 수집 대상이 아닌 창에서는 본문을 열지 않고 변경 번호만 소비한다.
            self.reset_baseline()
            return None

        window = activity.window
        timing = activity.timing
        if window is None or timing is None:
            return None

        if self._privacy_policy.is_blocked(
            window.application,
            window.process_name,
        ):
            self.reset_baseline()
            return None

        stamp = self._stamp() if self._stamp is not None else None
        if stamp is not None:
            sequence, owner = stamp
            if not sequence or sequence == self._last_sequence:
                return None
            pending = self._pending_read
            if (owner != window.process_id
                    or (pending and pending[0][0] == sequence
                        and (pending[0] != stamp or pending[1] != activity.record_id))):
                # 잠금 해제 전 같은 PID의 다른 창으로 옮겼더라도 새 작업에 붙이지 않는다.
                self._last_sequence = sequence
                self._pending_read = None
                return None
            if not pending or pending[0] != stamp:
                self._pending_read = (stamp, activity.record_id, self._now().isoformat())
        content = self._clipboard_reader()
        if stamp is not None and self._stamp() != stamp:
            return None  # 읽는 동안 다른 앱이 바꾼 내용을 현재 작업에 연결하지 않는다.
        if content is None:
            # OpenClipboard가 잠겨 일시적으로 읽지 못한 경우 같은 시퀀스를 다음 폴링에서 재시도한다.
            return None
        if (not isinstance(content, str) or not content.strip()
                or len(content) > MAX_CLIPBOARD_TEXT_LENGTH
                or self._privacy_policy.contains_sensitive_data(content)):
            if stamp is not None:
                self._last_sequence = stamp[0]
                self._pending_read = None
            return None

        identity = (activity.record_id, content)
        # Windows 시퀀스가 있으면 같은 내용을 다시 복사한 것도 별도 사용자 이벤트다.
        if stamp is None and identity == self._last_content:
            return None

        record_id = self._get_store().save_clipboard_record(
            activity_record_id=int(activity.record_id),
            application=window.application,
            activity_started_at=timing.started_at,
            captured_at=self._pending_read[2] if stamp is not None else self._now().isoformat(),
            content=content,
        )
        # DB 쓰기 실패 시에는 같은 작업·같은 변경 번호일 때만 원래 복사 시각으로 다시 시도한다.
        if stamp is not None:
            self._last_sequence = stamp[0]
            self._pending_read = None
        self._last_content = identity
        return record_id

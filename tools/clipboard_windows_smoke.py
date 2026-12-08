"""GitHub 제공 Windows VM의 네이티브 복사부터 최근 기록의 복사 텍스트 표시까지 검증한다."""

import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor


def verify_clipboard(port, request):
    """격리된 빌드 검사의 임시 Backend에만 연결하고 실제 Win32 편집 창에서 복사한다."""
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("CLIPBOARD_SMOKE_RUNNER") != "github-hosted"):
        raise RuntimeError("클립보드 실사용 검사는 GitHub 제공 Windows VM에서만 실행합니다.")

    import win32api
    import win32clipboard
    import win32con
    import win32gui
    import win32process
    from PySide6.QtWidgets import QApplication

    from client.recent_records import RecentRecordsWidget

    app = QApplication.instance() or QApplication([])
    marker = "강써치 클립보드 검사 자료"
    first_title = "GangSearch clipboard source A"
    second_title = "GangSearch clipboard source B"
    windows = []
    desktop_headers = {"Content-Type": "application/json", "X-ContextTrace-Client": "desktop"}

    def wait_for(probe, label, timeout=15):
        """대기 중에도 EDIT의 메시지와 Qt 네트워크 응답을 실제 이벤트 루프에서 처리한다."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            value = probe()
            if value:
                return value
            time.sleep(0.03)
        raise AssertionError(label)

    def activate(source):
        """VM에서 전경 권한을 확인하고 획득 실패는 수집 성공과 구분한다."""
        foreground = win32gui.GetForegroundWindow()
        if foreground == source:
            return True
        thread = win32api.GetCurrentThreadId()
        other = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else thread
        attached = False
        try:
            if other != thread:
                win32process.AttachThreadInput(thread, other, True)
                attached = True
            win32gui.BringWindowToTop(source)
            win32gui.SetForegroundWindow(source)
        except win32gui.error:
            return False
        finally:
            if attached:
                win32process.AttachThreadInput(thread, other, False)
        return win32gui.GetForegroundWindow() == source

    def open_editor(title, text):
        """독립된 네이티브 최상위 창과 EDIT를 만들고 실제 전경·포커스가 확인될 때만 진행한다."""
        instance = win32api.GetModuleHandle(None)
        source = win32gui.CreateWindowEx(
            0, "STATIC", title, win32con.WS_OVERLAPPEDWINDOW, 40, 40, 360, 160, 0, 0, instance, None,
        )
        windows.append(source)
        edit = win32gui.CreateWindowEx(
            0, "EDIT", text, win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.WS_BORDER,
            10, 10, 290, 32, source, 0, instance, None,
        )
        win32gui.ShowWindow(source, win32con.SW_SHOW)
        wait_for(lambda: activate(source), "이 Windows 세션에서 테스트 창의 전경 권한을 얻지 못했습니다.")
        win32gui.SetFocus(edit)
        assert win32gui.GetFocus() == edit
        return source, edit

    def copy(source, edit):
        """기본 EDIT의 WM_COPY를 보내고 변경 번호와 실제 소유 창 PID를 확인한다."""
        assert win32gui.GetForegroundWindow() == source, "복사 전 테스트 창이 전경을 잃었습니다."
        before = win32clipboard.GetClipboardSequenceNumber()
        win32gui.SendMessage(edit, win32con.EM_SETSEL, 0, -1)
        win32gui.SendMessage(edit, win32con.WM_COPY, 0, 0)
        assert win32clipboard.GetClipboardSequenceNumber() != before, "WM_COPY로 클립보드가 바뀌지 않았습니다."
        owner = win32clipboard.GetClipboardOwner()
        assert owner and win32process.GetWindowThreadProcessId(owner)[1] == os.getpid(), "복사 소유 PID 불일치"

    # HTTP와 Windows 창이 같은 스레드에서 서로 응답을 기다리지 않도록 분리한다.
    with ThreadPoolExecutor(max_workers=1) as io:
        def api(*args):
            """패키지 EXE의 응답을 기다리는 동안 GUI 스레드는 계속 메시지를 처리한다."""
            pending = io.submit(request, *args)
            wait_for(pending.done, "패키지 Backend가 응답하지 않았습니다.")
            return pending.result()["data"]

        def activity_id(title):
            """제목과 프로세스가 실제 창과 일치하는 작업 ID만 사용한다."""
            current = api("/activity/current")
            window = current.get("window") or {}
            if (current["collection_status"] == "collecting" and window.get("window_title") == title
                    and window.get("process_id") == os.getpid() and current["record_id"]):
                # 실제 Windows 창에도 최소 관측 시간을 채운 뒤에만 작업 ID를 발급한다.
                assert current["timing"]["active_duration_ms"] >= 2000
                return current["record_id"]

        def entries(record_id):
            """지정한 작업에 실제 저장된 복사 기록만 조회한다."""
            result = api(f"/records/clipboard?record_id={record_id}")
            assert result["record_id"] == record_id
            return result["entries"]

        recent = None
        try:
            first_window, first_edit = open_editor(first_title, marker)
            first_id = wait_for(lambda: activity_id(first_title), "Backend가 복사 원본 창을 감지하지 못했습니다.")
            assert api("/privacy")["settings"]["clipboard_enabled"] is False
            copy(first_window, first_edit)  # 설정을 켜기 전에 복사한 내용은 수집 대상에서 제외된다.
            setting = api("/privacy/clipboard", b'{"clipboard_enabled":true}',
                          desktop_headers, "PUT")
            assert setting["settings"]["clipboard_enabled"] is True
            assert entries(first_id) == []
            for count in (1, 2):
                copy(first_window, first_edit)
                wait_for(lambda: len(entries(first_id)) == count, f"{count}번째 복사가 저장되지 않았습니다.")
            saved = entries(first_id)
            assert [entry["text"] for entry in saved] == [marker, marker]
            assert saved[0]["id"] != saved[1]["id"]

            second_window, second_edit = open_editor(second_title, "일시정지 중 복사 검사")
            assert first_window != second_window
            second_id = wait_for(lambda: activity_id(second_title), "다른 창으로의 전환을 감지하지 못했습니다.")
            assert first_id != second_id and entries(second_id) == []
            paused = api("/privacy/paused", b'{"paused":true}', desktop_headers, "PUT")
            assert paused["settings"]["paused"] is True
            copy(second_window, second_edit)
            assert api("/activity/current")["collection_status"] == "paused"
            assert entries(second_id) == [] and entries(first_id) == saved
            resumed = api("/privacy/paused", b'{"paused":false}', desktop_headers, "PUT")
            assert resumed["settings"]["paused"] is False
            resumed_id = wait_for(lambda: activity_id(second_title), "수집 재개 후 두 번째 창을 감지하지 못했습니다.")
            assert entries(resumed_id) == []

            # 설치한 제품 Client의 최근 기록에서 같은 행을 선택하고 실제 HTTP 응답을 표시한다.
            recent = RecentRecordsWidget(port)
            recent.show()
            recent.set_connected(True)
            wait_for(lambda: recent.loaded and {first_id, second_id} <= {r.id for r in recent.records},
                     "최근 기록 목록에 두 작업이 나타나지 않았습니다.")
            recent.detail_tabs.setCurrentWidget(recent.clipboard)
            for target in (first_id, second_id):
                row = next(i for i, record in enumerate(recent.records) if record.id == target)
                recent.table.selectRow(row)
                wait_for(lambda: recent.clipboard.record_id == target and recent.clipboard.loaded,
                         "선택 작업의 복사 텍스트 탭이 조회되지 않았습니다.")
                if target == first_id:
                    assert [entry.id for entry in recent.clipboard.entries] == [entry["id"] for entry in saved]
                    assert recent.clipboard.text.toPlainText() == marker
                else:
                    assert recent.clipboard.entries == [] and recent.clipboard.text.toPlainText() == ""
            # 같은 DB로 서버를 다시 띄운 뒤 원래 작업과 복사 항목이 그대로인지 대조한다.
            return first_id, saved
        finally:
            if recent is not None:
                recent.set_connected(False)
                recent.close()
            for source in reversed(windows):
                win32gui.DestroyWindow(source)

"""GitHub Windows 시험에서 합성 창 사이의 실제 전경 전환을 확인한다."""

import time
from contextlib import contextmanager

import win32api
import win32con
import win32gui
import win32process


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


@contextmanager
def other_window(title):
    """브라우저의 탭을 건드리지 않고 Win32 창으로 전환했다가 원래 창으로 돌아간다."""
    browser = win32gui.GetForegroundWindow()
    assert browser and win32gui.GetClassName(browser).startswith("Chrome_WidgetWin_")
    window = win32gui.CreateWindowEx(0, "STATIC", title, win32con.WS_OVERLAPPEDWINDOW,
                                     40, 40, 360, 160, 0, 0, win32api.GetModuleHandle(None), None)

    def focus(hwnd):
        deadline = time.monotonic() + 8
        while not activate(hwnd):
            assert time.monotonic() < deadline, "시험 창의 실제 전경 전환을 확인하지 못했습니다."
            win32gui.PumpWaitingMessages()
            time.sleep(0.05)

    try:
        win32gui.ShowWindow(window, win32con.SW_SHOW)
        focus(window)
        yield win32gui.PumpWaitingMessages
    finally:
        win32gui.DestroyWindow(window)
        focus(browser)

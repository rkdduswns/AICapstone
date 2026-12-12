"""Windows의 현재 활성 창 정보를 수집하는 모듈."""

import ctypes
import re
from ctypes import wintypes

from shared.records import reserved_windows_path

# 프로세스 정보 조회에 필요한 Windows API 접근 권한
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Windows API 함수가 사용할 DLL을 불러온다.
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# Windows API가 핸들과 문자열을 올바른 형식으로 주고받도록
# 각 함수의 인자 타입과 반환 타입을 명시한다.
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND

user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int

user32.GetWindowTextW.argtypes = [
    wintypes.HWND,
    wintypes.LPWSTR,
    ctypes.c_int,
]
user32.GetWindowTextW.restype = ctypes.c_int

user32.GetWindowThreadProcessId.argtypes = [
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

kernel32.OpenProcess.argtypes = [
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
]
kernel32.OpenProcess.restype = wintypes.HANDLE

kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def get_active_window_handle() -> int | None:
    """현재 활성 창의 핸들을 반환한다.

    활성 창이 없거나 핸들을 가져오지 못하면 None을 반환한다.
    """
    # GetForegroundWindow는 현재 사용자가 보고 있는 최상위 창의 핸들을 반환한다.
    handle = user32.GetForegroundWindow()

    if not handle:
        return None

    return int(handle)


def get_window_title(handle: int) -> str:
    """창 핸들을 이용해 창 제목을 가져온다.

    제목을 가져올 수 없는 경우 빈 문자열을 반환한다.
    """
    # 먼저 제목의 길이를 확인해 필요한 버퍼 크기를 계산한다.
    title_length = user32.GetWindowTextLengthW(handle)

    if title_length <= 0:
        return ""

    # Windows API가 기록할 수 있도록 제목 길이보다 1 크게 버퍼를 만든다.
    title_buffer = ctypes.create_unicode_buffer(title_length + 1)

    # 창 제목을 버퍼에 복사하고 실제 복사된 문자 수를 확인한다.
    copied_length = user32.GetWindowTextW(
        handle,
        title_buffer,
        len(title_buffer),
    )

    if copied_length <= 0:
        return ""

    return title_buffer.value

def get_process_id(handle: int) -> int | None:
    """창 핸들에 연결된 프로세스 ID를 반환한다.

    프로세스 ID를 가져오지 못하면 None을 반환한다.
    """
    # Windows API가 프로세스 ID를 기록할 변수
    process_id = wintypes.DWORD()

    # 창을 소유한 스레드 ID와 프로세스 ID를 가져온다.
    # 이 함수의 반환값은 스레드 ID이므로 process_id 변수를 별도로 확인한다.
    user32.GetWindowThreadProcessId(
        handle,
        ctypes.byref(process_id),
    )

    if process_id.value == 0:
        return None

    return int(process_id.value)

def get_process_name(process_id: int) -> str | None:
    """프로세스 ID에 해당하는 실행 파일 이름을 반환한다.

    프로세스 정보를 읽을 수 없거나 이름을 가져오지 못하면 None을 반환한다.
    """
    # 지정한 프로세스의 정보를 조회할 수 있도록 핸들을 연다.
    process_handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION,
        False,
        process_id,
    )

    if not process_handle:
        return None

    try:
        # 실행 파일 경로를 저장할 유니코드 버퍼를 준비한다.
        path_buffer = ctypes.create_unicode_buffer(1024)
        path_length = wintypes.DWORD(len(path_buffer))

        # 프로세스의 실행 파일 전체 경로를 가져온다.
        success = kernel32.QueryFullProcessImageNameW(
            process_handle,
            0,
            path_buffer,
            ctypes.byref(path_length),
        )

        if not success:
            return None

        # 전체 경로에서 실행 파일 이름만 분리한다.
        return path_buffer.value.rsplit("\\", 1)[-1]

    finally:
        # 프로세스 핸들은 사용 후 반드시 닫아 리소스 누수를 방지한다.
        kernel32.CloseHandle(process_handle)

        # 실행 파일 이름을 사용자에게 표시할 앱 이름으로 변환한다.
APP_NAME_MAP = {
    "code.exe": "Visual Studio Code",
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "firefox.exe": "Mozilla Firefox",
    "explorer.exe": "파일 탐색기",
    "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel",
    "powerpnt.exe": "Microsoft PowerPoint",
}


def normalize_app_name(process_name: str) -> str:
    """실행 파일 이름을 사용자에게 표시할 앱 이름으로 변환한다.

    등록되지 않은 프로그램은 실행 파일 이름을 그대로 반환한다.
    """
    # 대소문자 차이와 관계없이 앱 이름을 찾을 수 있도록 소문자로 변환한다.
    normalized_name = APP_NAME_MAP.get(process_name.lower())

    if normalized_name:
        return normalized_name

    return process_name

def is_gangsearch_window(handle: int) -> bool:
    """원본 Qt 창과 그 소유 대화상자를 식별하며 다른 Python 앱은 제외하지 않는다."""
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetPropW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.GetPropW.restype = wintypes.HANDLE
    owner = user32.GetAncestor(handle, 3) or handle  # GA_ROOTOWNER
    return bool(user32.GetPropW(owner, "GangSearch.Desktop.Window"))


def _title_path(process, title):
    """지원 앱의 저장된 제목에서 전체 경로 후보 하나만 분리한다."""
    if process == "adobe premiere pro.exe":
        # 한글/영문판 모두 앱 제목 뒤에 열린 프로젝트의 절대 경로와 미저장 표시(*)를 붙인다.
        project = re.fullmatch(r"(?:.*? - )?([A-Za-z]:[\\/].+?\.prproj)\s*\*?\s*", title, re.IGNORECASE)
        return project.group(1) if project else None
    viewers = {
        "winword.exe": ("Word",), "excel.exe": ("Excel",), "powerpnt.exe": ("PowerPoint",),
        "acrord32.exe": ("Adobe Acrobat Reader",), "acrobat.exe": ("Adobe Acrobat",),
        "sumatrapdf.exe": ("SumatraPDF",), "notepad.exe": ("Notepad", "메모장"),
        "hwp.exe": ("한글", "한컴오피스 한글"),
    }
    if process not in viewers:
        return None
    for name in viewers[process]:
        if title.endswith(" - " + name):
            return title.removesuffix(" - " + name)
    return title


def _active_document_path(process: str, handle: int) -> str | None:
    """실행 중인 편집기의 활성 문서 창이 Windows 전경 HWND와 일치할 때만 경로를 읽는다."""
    applications = {"winword.exe": "Word.Application", "excel.exe": "Excel.Application",
                    "powerpnt.exe": "PowerPoint.Application", "hwp.exe": "HWPFrame.HwpObject"}
    if process not in applications:
        return None
    try:
        from win32com.client import Dispatch, GetActiveObject

        if process == "hwp.exe":
            # 한글은 열린 인스턴스를 !HwpObject.<버전>.<번호>라는 이름으로 등록한다.
            # 다른 문서의 본문이나 경로를 읽기 전에 같은 HWND인지 확인한다.
            import pythoncom

            running = pythoncom.GetRunningObjectTable()
            context = pythoncom.CreateBindCtx(0)
            for moniker in running.EnumRunning():
                if not moniker.GetDisplayName(context, None).startswith("!HwpObject."):
                    continue
                instance = running.GetObject(moniker).QueryInterface(pythoncom.IID_IDispatch)
                window = Dispatch(instance).XHwpWindows.Active_XHwpWindow
                if window.WindowHandle == handle:
                    document = window.XHwpDocuments.Active_XHwpDocument
                    return str(document.FullName) if document.Path else None
            return None
        app = GetActiveObject(applications[process])
        window = app.ActiveWindow
        if window.Hwnd != handle:
            return None
        if process == "powerpnt.exe":
            document = window.Presentation
        elif process == "excel.exe":
            document = window.ActiveSheet.Parent
        else:
            document = window.Document
        return str(document.FullName) if document.Path else None
    except Exception:
        # COM 미등록·다른 인스턴스·모달 창 등에서는 앱을 새로 실행하지 않는다.
        return None


def get_original_path(handle: int, process_name: str, title: str, policy) -> str | None:
    """현재 창의 경로를 얻은 뒤 같은 창이 계속 활성인지 확인한다."""
    process = process_name.casefold()
    candidate = _title_path(process, title)
    if candidate is None:
        return None
    candidate = _active_document_path(process, handle) or candidate
    if get_active_window_handle() == handle and get_window_title(handle) == title:
        return verified_local_file(candidate, policy)
    return None


def recorded_original_path(process_name: str, window_title: str, policy):
    """기록 재방문 시 당시 제목에 남은 전체 경로만 재확인한다."""
    candidate = _title_path(process_name.casefold(), window_title)
    if candidate and "[REDACTED]" not in window_title and not policy.contains_sensitive_data(window_title):
        return verified_local_file(candidate, policy)
    return None


def verified_local_file(candidate, policy):
    """민감 경로·네트워크·재분석 지점을 제외하고 정확한 로컬 파일만 허용한다."""
    from pathlib import Path

    if policy.contains_sensitive_data(candidate):
        return None
    path = Path(candidate)
    if (not path.is_absolute() or len(path.drive) != 2 or ".." in path.parts
            or any(part.endswith((".", " ")) or any(c in '<>:"|?*' for c in part)
                   for part in path.parts[1:]) or reserved_windows_path(path)):
        return None
    try:
        # 이동식·네트워크 드라이브 및 파일 시스템 재분석 지점은 자동으로 열지 않는다.
        if kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor)) != 3:
            return None
        if any(p.lstat().st_file_attributes & 0x400 for p in (*reversed(path.parents), path)):
            return None
        if path.is_file():
            return str(path)
    except OSError:
        pass
    return None

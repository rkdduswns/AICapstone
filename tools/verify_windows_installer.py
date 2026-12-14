"""새 GitHub Windows VM에서 실제 사용자별 설치·업그레이드·바로 가기·제거를 검증한다."""

import argparse
import hashlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def files_under(directory):
    return {p.relative_to(directory): digest(p) for p in directory.rglob("*") if p.is_file()}


def execute_shortcut(path, result):
    """ShellExecuteEx로 원본 .lnk를 열고 Windows가 반환한 실제 프로세스 ID만 전달한다."""
    import win32con
    import win32process
    from win32com.shell import shell, shellcon

    flags = shellcon.SEE_MASK_NOCLOSEPROCESS | shellcon.SEE_MASK_FLAG_NO_UI | 0x100  # SEE_MASK_NOASYNC
    handle = shell.ShellExecuteEx(fMask=flags, lpVerb="open", lpFile=str(path), nShow=win32con.SW_SHOWNORMAL)["hProcess"]
    assert handle, "Shell did not return the launched shortcut process"
    try:
        result.write_text(str(win32process.GetProcessId(handle)), encoding="ascii")
    finally:
        handle.Close()


def verify_setup_window(install, profile, shortcut, expected_args):
    """실제 설치한 Client의 초기 설정 창과 입력 전 수집 중지 상태를 독립 프로필에서 확인한다."""
    import httpx
    import psutil
    import pywintypes
    import win32con
    import win32event
    import win32gui
    import win32process

    profile.mkdir()
    # 시작 메뉴 링크가 가리키는 LocalAppData는 실제 설치 경로로 두고 개인 DB 홈을 분리한다.
    environment = dict(os.environ, USERPROFILE=str(profile))
    for name in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM",
                 "QT_QPA_PLATFORM_PLUGIN_PATH", "CONTEXTTRACE_BROWSER_TOKEN", "GANGSEARCH_BROWSER_TOKEN"):
        environment.pop(name, None)
    port = 8765
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0, "Default port required for the original installed shortcut"
    result = profile / "launched-pid.txt"
    subprocess.run([sys.executable, __file__, "--execute-shortcut", str(shortcut), str(result)],
                   env=environment, check=True, timeout=30)
    tree = psutil.Process(int(result.read_text(encoding="ascii")))
    assert Path(tree.exe()).samefile(install / "강써치-Client.exe"), "Shell launched the wrong installed file"
    assert tree.cmdline()[1:] == expected_args, f"Installed shortcut arguments differ from {expected_args}"
    assert Path(tree.cwd()).samefile(install), "Shell launched from the wrong working directory"
    title = "강써치 통합 설정"
    captions = {title, *(f"{title} {dash} 강써치" for dash in ("-", "–", "—"))}
    database = profile / ".contexttrace/activity.db"
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=1) as api:
        try:
            deadline = time.monotonic() + 95
            while time.monotonic() < deadline:
                assert tree.is_running(), "Installed Client exited before its setup was ready"
                processes = {}
                for process in [tree, *tree.children(recursive=True)]:
                    try:
                        processes[process.pid] = process.name()
                    except psutil.NoSuchProcess:
                        continue
                visible = []

                def inspect_window(hwnd, _):
                    try:
                        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                        if pid in processes and win32gui.IsWindowVisible(hwnd):
                            caption = win32gui.GetWindowText(hwnd)
                            visible.append(caption[:80] if caption.startswith("강써치") else "<other owned window>")
                    except pywintypes.error:
                        pass

                win32gui.EnumWindows(inspect_window, None)
                status, paused, count = None, None, None
                try:
                    response = api.get("/privacy")
                except httpx.RequestError:
                    pass
                else:
                    status = response.status_code
                    paused = response.raise_for_status().json()["data"]["settings"]["paused"]
                    count = len(api.get("/records/recent").raise_for_status().json()["data"]["records"])
                    assert paused is True and count == 0, "Fresh installed app collected before consent"
                if any(caption in captions for caption in visible) and paused and database.is_file():
                    print(f"Actual Start menu shortcut opened the installed wizard with {expected_args}, "
                          "a paused, empty database, and the expected working directory.")
                    break
                time.sleep(0.2)
            else:
                raise AssertionError(f"Installed wizard readiness: windows={visible}, "
                                     f"processes={sorted(set(processes.values()))}, HTTP={status}, "
                                     f"paused={paused}, records={count}, isolated_db={database.is_file()}")
        finally:
            # 종료는 시험 Client의 자식만 대상으로 한다. 먼저 소유 Backend의 정상 종료 이벤트를 보낸다.
            owned = tree.children(recursive=True) if tree.is_running() else []
            workers = []
            for child in owned:
                try:
                    args = child.cmdline()
                    if ("--backend-worker" in args and "--stop-event" in args
                            and Path(child.exe()).parent.samefile(install)):
                        workers.append(child)
                        event = win32event.OpenEvent(win32event.EVENT_MODIFY_STATE, False,
                                                     args[args.index("--stop-event") + 1])
                        try:
                            win32event.SetEvent(event)
                        finally:
                            event.Close()
                except (psutil.NoSuchProcess, OSError, pywintypes.error):
                    continue
            psutil.wait_procs(workers, timeout=8)
            gui_pids = {tree.pid, *(child.pid for child in owned)}

            def end_test_window(hwnd, _):
                try:
                    if win32process.GetWindowThreadProcessId(hwnd)[1] in gui_pids:
                        win32gui.PostMessage(hwnd, win32con.WM_ENDSESSION, 1, 0)
                except pywintypes.error:
                    pass  # 앞선 종료 알림을 처리한 창은 열거 중에도 사라질 수 있다.

            # 완료하기 전 중단한 GUI도 임시 시험 프로필과 함께 정리한다.
            if tree.is_running():
                win32gui.EnumWindows(end_test_window, None)
                try:
                    tree.wait(timeout=4)
                except psutil.TimeoutExpired:
                    subprocess.run(["taskkill", "/PID", str(tree.pid), "/T", "/F"], capture_output=True, check=False)
                    tree.wait(timeout=15)
            _, survivors = psutil.wait_procs(owned, timeout=8)
            assert not survivors, "Installed Client left owned processes after the setup check"
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1", port)) != 0, "Owned Backend still listening"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-packaged-app", action="store_true")
    parser.add_argument("--execute-shortcut", nargs=2, type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("SETUP_SMOKE_RUNNER") != "github-hosted"):
        raise SystemExit("사용자별 설치 검사는 새 GitHub 제공 Windows VM에서만 실행합니다.")
    if args.execute_shortcut:
        execute_shortcut(*args.execute_shortcut)
        return
    import pythoncom
    import pywintypes
    import win32con
    import win32file
    from win32com.shell import shell, shellcon

    install = Path(os.environ["LOCALAPPDATA"]) / "Programs/GangSearch"
    group = Path(shell.SHGetFolderPath(0, shellcon.CSIDL_PROGRAMS, None, 0)) / "강써치"
    assert not install.exists() and not group.exists(), "Fresh Windows user required"
    payload = ROOT / "dist/강써치-Windows-x64"
    setup = ROOT / "dist/강써치-설치.exe"
    profile = Path.home() / ".contexttrace"
    profile_before = (profile.exists(), files_under(profile))
    expected = files_under(payload)
    assert all(Path(name) in expected for name in (
        "강써치-Client.exe", "강써치-Backend.exe", "browser-extension/manifest.json",
        "models/multilingual-e5-small/model.onnx", "setup_ollama_windows.ps1",
    ))
    for relative, checksum in files_under(ROOT / "src/browser/extension").items():
        assert expected[Path("browser-extension") / relative] == checksum

    def verify_install(stage):
        for relative, checksum in expected.items():
            assert digest(install / relative) == checksum, f"Installed payload differs: {relative}"
        for index, (name, parameters) in enumerate((("강써치", ""), ("강써치 초기 설정", "--setup"))):
            path = group / f"{name}.lnk"
            assert path.is_file(), f"Missing Start menu shortcut: {name}"
            link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                              shell.IID_IShellLink)
            value, working_dir, arguments = "", "", None
            try:
                link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
                arguments = link.GetArguments()
                working_dir = link.GetWorkingDirectory()
                value = link.GetPath(0)[0] or link.GetPath(4)[0]  # SLGP_RAWPATH
                if not value and link.GetIDList():
                    value = shell.SHGetNameFromIDList(link.GetIDList(), shellcon.SIGDN_FILESYSPATH)
            except pywintypes.com_error:
                pass
            if not (value and working_dir) or arguments != parameters:
                print(f"Checking shell-only shortcut by process identity: {name}, {path.stat().st_size} bytes, "
                      f"target={value!r}, working_dir={working_dir!r}, arguments={arguments!r}")
                verify_setup_window(install, Path(temporary) / f"{stage}-shortcut-{index}", path, parameters.split())
                continue
            target = Path(os.path.expandvars(value))
            expected_target = install / "강써치-Client.exe"
            assert target.is_file() and target.samefile(expected_target), (
                f"Shortcut {name}: path={path}, size={path.stat().st_size}, target={value!r}, expected={expected_target}")
            working = Path(os.path.expandvars(working_dir))
            assert working.is_dir() and working.samefile(install), (
                f"Shortcut {name}: working dir={working}, expected={install}")
        assert (profile.exists(), files_under(profile)) == profile_before, "Installer modified application data"

    with TemporaryDirectory() as temporary:
        def run(executable, log_name):
            log = Path(temporary) / log_name
            try:
                subprocess.run([str(executable), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                                f"/LOG={log}"], timeout=240, check=True)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if log.is_file():
                    print("\n".join(log.read_text(encoding="utf-8-sig", errors="replace").splitlines()[-20:]))
                raise

        run(setup, "install.log")
        verify_install("installed")
        note = install / "user-created-test-note.txt"
        note.write_text("synthetic user file", encoding="ascii")
        (install / "README.md").write_text("synthetic outdated file", encoding="ascii")
        run(setup, "upgrade.log")
        verify_install("updated")
        assert note.read_text(encoding="ascii") == "synthetic user file"
        if args.verify_packaged_app:
            verify_setup_window(install, Path(temporary) / "wizard-profile", group / "강써치 초기 설정.lnk", ["--setup"])
            subprocess.run([sys.executable, str(ROOT / "tools/smoke_windows_exe.py"), "--github-clipboard",
                            "--github-browser", "--installed-package", str(install)], check=True, timeout=900)
            # 프로그램 자체가 생성한 자료도 제거 프로그램에서 보존해야 한다.
            profile_before = (profile.exists(), files_under(profile))
        [uninstaller] = install.glob("unins*.exe")
        run(uninstaller, "uninstall.log")
        # 최초 unins 프로세스가 종료된 뒤 별도 임시 사본이 파일과 로그를 마저 정리한다.
        log = Path(temporary) / "uninstall.log"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if not uninstaller.exists() and log.exists():
                try:
                    handle = win32file.CreateFile(str(log), win32con.GENERIC_READ, 0, None,
                                                  win32con.OPEN_EXISTING, win32con.FILE_ATTRIBUTE_NORMAL, None)
                except pywintypes.error as error:
                    if error.winerror not in (32, 33):  # 공유/잠금 해제 대기
                        raise
                else:
                    handle.Close()
                    break
            time.sleep(0.15)
        else:
            raise AssertionError("Uninstaller did not finish self-removal and release its log")
        assert all(not (install / relative).exists() for relative in expected)
        assert not group.exists() and (profile.exists(), files_under(profile)) == profile_before
        assert note.read_text(encoding="ascii") == "synthetic user file"
        note.unlink()
    print(f"Verified per-user install and upgrade of {len(expected)} files, both shortcuts, "
          "and uninstall preserving user files.")


if __name__ == "__main__":
    main()

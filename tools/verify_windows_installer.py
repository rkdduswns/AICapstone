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


def verify_setup_window(install, profile, shortcut_target, shortcut_args):
    """실제 설치한 Client의 초기 설정 창과 입력 전 수집 중지 상태를 독립 프로필에서 확인한다."""
    import httpx
    import psutil
    import pywintypes
    import win32con
    import win32event
    import win32gui
    import win32process

    profile.mkdir()
    local, roaming = profile / "AppData/Local", profile / "AppData/Roaming"
    local.mkdir(parents=True)
    roaming.mkdir()
    environment = dict(os.environ, USERPROFILE=str(profile), LOCALAPPDATA=str(local), APPDATA=str(roaming))
    for name in ("PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM",
                 "QT_QPA_PLATFORM_PLUGIN_PATH", "CONTEXTTRACE_BROWSER_TOKEN", "GANGSEARCH_BROWSER_TOKEN"):
        environment.pop(name, None)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    client = subprocess.Popen([str(shortcut_target), shortcut_args, "--port", str(port)],
                              cwd=install, env=environment, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    tree = psutil.Process(client.pid)
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=1) as api:
        try:
            deadline = time.monotonic() + 95
            while time.monotonic() < deadline:
                assert client.poll() is None, "Installed Client exited before its setup was ready"
                window = win32gui.FindWindow(None, "강써치 통합 설정")
                if window and win32gui.IsWindowVisible(window):
                    pid = win32process.GetWindowThreadProcessId(window)[1]
                    if pid in {p.pid for p in [tree, *tree.children(recursive=True)]}:
                        try:
                            response = api.get("/privacy")
                        except httpx.RequestError:
                            pass
                        else:
                            assert response.raise_for_status().json()["data"]["settings"]["paused"] is True
                            assert api.get("/records/recent").raise_for_status().json()["data"]["records"] == []
                            assert (profile / ".contexttrace/activity.db").is_file()
                            print("Installed Client --setup displayed its native wizard with a paused, empty database.")
                            break
                time.sleep(0.2)
            else:
                raise AssertionError("Installed Client did not show its setup window and isolated backend")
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
            gui_pids = {client.pid, *(child.pid for child in owned)}

            def end_test_window(hwnd, _):
                if win32process.GetWindowThreadProcessId(hwnd)[1] in gui_pids:
                    win32gui.PostMessage(hwnd, win32con.WM_ENDSESSION, 1, 0)

            # 완료하기 전 중단한 GUI도 임시 시험 프로필과 함께 정리한다.
            if client.poll() is None:
                win32gui.EnumWindows(end_test_window, None)
                try:
                    client.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    subprocess.run(["taskkill", "/PID", str(client.pid), "/T", "/F"], capture_output=True, check=False)
                    client.wait(timeout=15)
            _, survivors = psutil.wait_procs(owned, timeout=8)
            assert not survivors, "Installed Client left owned processes after the setup check"
            with socket.socket() as probe:
                assert probe.connect_ex(("127.0.0.1", port)) != 0, "Owned Backend still listening"


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-packaged-app", action="store_true")
    args = parser.parse_args()
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("SETUP_SMOKE_RUNNER") != "github-hosted"):
        raise SystemExit("사용자별 설치 검사는 새 GitHub 제공 Windows VM에서만 실행합니다.")
    from win32com.client import Dispatch

    install = Path(os.environ["LOCALAPPDATA"]) / "Programs/GangSearch"
    shell = Dispatch("WScript.Shell")
    group = Path(shell.SpecialFolders("Programs")) / "강써치"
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

    def verify_install():
        for relative, checksum in expected.items():
            assert digest(install / relative) == checksum, f"Installed payload differs: {relative}"
        for name, parameters in (("강써치", ""), ("강써치 초기 설정", "--setup")):
            path = group / f"{name}.lnk"
            assert path.is_file(), f"Missing Start menu shortcut: {name}"
            link = shell.CreateShortcut(str(path))
            target = Path(os.path.expandvars(link.TargetPath))
            expected_target = install / "강써치-Client.exe"
            assert target.is_file() and target.samefile(expected_target), (
                f"Shortcut {name}: target={target}, resolved={target.resolve()}, expected={expected_target}")
            working = Path(os.path.expandvars(link.WorkingDirectory))
            assert working.is_dir() and working.samefile(install), (
                f"Shortcut {name}: working dir={working}, expected={install}")
            assert link.Arguments == parameters, f"Shortcut {name}: unexpected arguments {link.Arguments!r}"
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
        verify_install()
        note = install / "user-created-test-note.txt"
        note.write_text("synthetic user file", encoding="ascii")
        (install / "README.md").write_text("synthetic outdated file", encoding="ascii")
        run(setup, "upgrade.log")
        verify_install()
        assert note.read_text(encoding="ascii") == "synthetic user file"
        if args.verify_packaged_app:
            # 실제 바로 가기에서 읽은 대상과 인수를 격리 환경에서 실행한다.
            shortcut = shell.CreateShortcut(str(group / "강써치 초기 설정.lnk"))
            verify_setup_window(install, Path(temporary) / "wizard-profile",
                                os.path.expandvars(shortcut.TargetPath), shortcut.Arguments)
            subprocess.run([sys.executable, str(ROOT / "tools/smoke_windows_exe.py"), "--github-clipboard",
                            "--github-browser", "--installed-package", str(install)], check=True, timeout=900)
            # 프로그램 자체가 생성한 자료도 제거 프로그램에서 보존해야 한다.
            profile_before = (profile.exists(), files_under(profile))
        [uninstaller] = install.glob("unins*.exe")
        run(uninstaller, "uninstall.log")
        assert all(not (install / relative).exists() for relative in expected)
        assert not group.exists() and (profile.exists(), files_under(profile)) == profile_before
        assert note.read_text(encoding="ascii") == "synthetic user file"
        note.unlink()
        install.rmdir()
    print(f"Verified per-user install and upgrade of {len(expected)} files, both shortcuts, "
          "and uninstall preserving user files.")


if __name__ == "__main__":
    main()

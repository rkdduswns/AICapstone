"""새 GitHub Windows VM에서 실제 사용자별 설치·업그레이드·바로 가기·제거를 검증한다."""

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def files_under(directory):
    return {p.relative_to(directory): digest(p) for p in directory.rglob("*") if p.is_file()}


def main():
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
            assert Path(link.TargetPath) == install / "강써치-Client.exe"
            assert link.Arguments == parameters and Path(link.WorkingDirectory) == install
        assert (profile.exists(), files_under(profile)) == profile_before, "Installer modified application data"

    with TemporaryDirectory() as temporary:
        def run(executable, log_name):
            subprocess.run([str(executable), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                            f"/LOG={Path(temporary) / log_name}"], timeout=240, check=True)

        run(setup, "install.log")
        verify_install()
        note = install / "user-created-test-note.txt"
        note.write_text("synthetic user file", encoding="ascii")
        (install / "README.md").write_text("synthetic outdated file", encoding="ascii")
        run(setup, "upgrade.log")
        verify_install()
        assert note.read_text(encoding="ascii") == "synthetic user file"
        if args.verify_packaged_app:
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

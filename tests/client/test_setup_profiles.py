"""통합 설정에서 선택한 프로필만 Chrome·Edge 실행 인자로 전달하는지 확인한다."""

import json
import sys
from types import SimpleNamespace

import pytest

from client.onboarding import browser_profiles, open_setup_browser


@pytest.mark.parametrize(("browser", "vendor", "exe"), [
    ("Chrome", "Google/Chrome", "chrome.exe"), ("Edge", "Microsoft/Edge", "msedge.exe"),
])
def test_profile_launch_arguments_and_disappearing_profile(browser, vendor, exe, tmp_path, monkeypatch):
    """경로에 공백이 있어도 단일 인자로 전달하며 삭제된 프로필은 다시 만들지 않는다."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / vendor / "User Data"
    for folder in ("Default", "Profile 1", "Guest Profile", "System Profile", "Profile 7"):
        (root / folder).mkdir(parents=True)
        (root / folder / "Preferences").write_text("{}")
    profiles = {
        "Default": {"name": "개인"}, "Profile 1": {"name": "모임 자료", "user_name": "not-for-launch"},
        "Profile 2": {"name": "삭제됨"}, "Profile 7": {"is_omitted_from_profile_list": True},
        "Guest Profile": {}, "System Profile": {}, "../Default": {}, "--other": {},
    }
    state = {"profile": {"info_cache": profiles, "last_used": "Profile 1"}}
    (root / "Local State").write_text(json.dumps(state), encoding="utf-8")
    assert list(browser_profiles(browser).items()) == [("Profile 1", "모임 자료"), ("Default", "개인")]

    def no_registry(*args):
        raise OSError

    def launch(path, args):
        calls.append((path, args))
        return True, 42

    # 가짜 레지스트리와 프로그램 경로만 쓰고 실제 프로세스는 시작하지 않는다.
    monkeypatch.setitem(sys.modules, "winreg", SimpleNamespace(
        HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2, OpenKey=no_registry))
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    path = tmp_path / vendor / "Application" / exe
    path.parent.mkdir()
    path.touch()
    monkeypatch.setattr("client.onboarding.QProcess", SimpleNamespace(startDetached=launch))
    calls = []
    link = f"http://127.0.0.1:8765/browser/setup?extension={'a' * 32}&manager={browser.lower()}"
    assert open_setup_browser(browser, link, "Profile 1")
    (root / "Profile 1/Preferences").unlink()
    assert not open_setup_browser(browser, link, "Profile 1")
    assert not open_setup_browser(browser, link, "--other")
    assert calls == [(str(path), ["--profile-directory=Profile 1", link])]


@pytest.mark.parametrize("value", [b"", b"{", b"null", b'{"profile":{"info_cache":[]}}'])
def test_unreadable_profile_list_does_not_break_setup(value, tmp_path, monkeypatch):
    """첫 실행이나 브라우저의 설정 파일 교체 중에는 프로그램이 프로필을 임의로 지정하지 않는다."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root = tmp_path / "Google/Chrome/User Data"
    root.mkdir(parents=True)
    assert browser_profiles("Chrome") == {}
    (root / "Local State").write_bytes(value)
    assert browser_profiles("Chrome") == {}

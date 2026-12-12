"""Qt 화면을 사용하는 단위·통합 테스트의 사용자 설정을 격리한다."""

import pytest


@pytest.fixture
def tab_settings(monkeypatch, tmp_path):
    """실제 사용자의 탭 순서를 읽거나 덮어쓰지 않고 테스트마다 독립된 설정을 쓴다."""
    from PySide6.QtCore import QSettings

    path = str(tmp_path / "tabs.ini")
    monkeypatch.setattr("client.ordered_tabs.QSettings", lambda *_: QSettings(path, QSettings.Format.IniFormat))
    return QSettings(path, QSettings.Format.IniFormat)

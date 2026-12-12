"""서버 연결 재시도에서 단일 실행 잠금과 지정 DB가 유지되는지 확인한다."""

import json
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from client.application_window import ApplicationWindow
from desktop import launcher
from shared.protocol import HealthResponse, HealthStatus


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """실제 서버나 사용자 잠금 대신 임시 경로와 수동으로 응답하는 상태 조회를 쓴다."""
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    monkeypatch.setattr(launcher, "_lock_path", lambda port: str(tmp_path / "gs-retry.lock"))
    window = ApplicationWindow()
    supervisor = launcher.BackendSupervisor(window, 8765, tmp_path / "selected.db")
    probes = []
    monkeypatch.setattr(supervisor.probe, "get", probes.append)
    try:
        yield supervisor, window.management.button, probes
    finally:
        supervisor.stop()
        window.close()


def test_retry_keeps_lock_and_rechecks_explicit_db(desktop):
    """외부 서버를 만난 뒤 재시도해도 묵시적으로 다른 DB를 쓰거나 확인을 중복 전송하지 않는다."""
    supervisor, button, probes = desktop
    health = json.dumps(asdict(HealthResponse(HealthStatus("fixture")))).encode()
    supervisor.start()
    for attempt in range(2):
        assert supervisor.state == "probing"
        assert probes == ["/health"] * (attempt + 1)
        supervisor.probe.received.emit(health)
        assert supervisor.state == "failed" and button.isEnabled()
        assert supervisor.lock.isLocked() and not supervisor.owns_backend
        button.click()
        button.click()
    assert probes == ["/health"] * 3


def test_exited_owned_server_can_be_retried_from_same_window(desktop, monkeypatch):
    """소유 worker 종료 후 살아 있는 프로세스 참조나 중복 worker 없이 같은 포트를 다시 조사한다."""
    supervisor, button, probes = desktop
    supervisor.start()
    supervisor.state = "ready_owned"
    supervisor.process = SimpleNamespace(poll=lambda: 1, wait=lambda timeout: 1)
    supervisor._tick()
    assert supervisor.state == "failed" and button.isEnabled()
    button.click()
    assert supervisor.state == "probing" and probes == ["/health", "/health"]
    assert supervisor.lock.isLocked() and not supervisor.owns_backend
    starts = []
    monkeypatch.setattr(supervisor, "_spawn", lambda: starts.append(supervisor.db_path))
    supervisor.probe.failed.emit("network", 0)
    assert starts == [supervisor.db_path]

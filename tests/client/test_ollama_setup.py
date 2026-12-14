"""실제 설치·다운로드 없이 일반 Windows 실행의 모델 준비와 재시도를 확인한다."""

import json
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from client.application_window import ApplicationWindow
from desktop import ollama_setup
from desktop.launcher import BackendSupervisor
from shared.protocol import API_VERSION, SERVICE_NAME

MODEL = "sample/model:3b"
ENDPOINT = "http://127.0.0.1:21434"


def test_installer_starts_checks_on_consent_and_restores_manual_status_on_opt_out(monkeypatch):
    app = QApplication.instance() or QApplication([])
    window = ApplicationWindow()
    supervisor = BackendSupervisor(window, 8765, prepare_ollama=True, setup_requested=True)
    probes = []
    monkeypatch.setattr(window.management.model_client, "check", lambda: probes.append(True))
    try:
        supervisor.state = "ready_owned"
        supervisor._connection_changed(True)
        assert supervisor.ollama is None and not probes
        supervisor.configure_ollama(True)
        supervisor.configure_ollama(True)
        assert supervisor.ollama is not None and len(probes) == 1
        supervisor.configure_ollama(False)
        assert supervisor.ollama is None
        supervisor._connection_changed(False)
        supervisor.state = "ready_owned"
        supervisor._connection_changed(True)
        assert len(probes) == 1
        window.management.model_button.click()
        assert len(probes) == 2
        supervisor.configure_ollama(True)
        assert len(probes) == 3
    finally:
        supervisor.stop()
        window.close()
        app.processEvents()


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    """설치 프로세스와 HTTP 경계를 대체해 호스트의 Ollama·모델 저장소를 건드리지 않는다."""
    app = QApplication.instance() or QApplication([])
    window = ApplicationWindow()
    supervisor = BackendSupervisor(window, 8765, prepare_ollama=True)
    supervisor.state = "ready_owned"
    coordinator = supervisor.ollama
    probes, starts = [], []
    child = SimpleNamespace(returncode=None)
    child.poll = lambda: child.returncode
    monkeypatch.setattr(ollama_setup.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    monkeypatch.setenv("PSModulePath", "C:/Program Files/PowerShell/7/Modules")
    monkeypatch.setattr(ollama_setup.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(window.management.model_client, "check", lambda: probes.append(True))

    def run(arguments, **options):
        starts.append((arguments, options))
        return child

    monkeypatch.setattr(ollama_setup.subprocess, "Popen", run)

    def respond(status, model=MODEL, endpoint=ENDPOINT):
        data = {"api_version": API_VERSION, "service": SERVICE_NAME, "status": status,
                "model": model, "endpoint": endpoint}
        window.management.model_client._received(json.dumps({"ok": True, "error": None, "data": data}).encode())

    try:
        yield supervisor, coordinator, probes, starts, child, respond
    finally:
        supervisor.stop()
        window.close()
        app.processEvents()


@pytest.mark.parametrize("initial", ["missing", "unreachable"])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_prepares_once_and_rechecks_after_reconnect(desktop, initial, exit_code):
    """새 설치·모델만 빠진 경우 모두 한 번 실행하고 실제 준비 확인 뒤 다운로드를 멈춘다."""
    supervisor, setup, probes, starts, child, respond = desktop
    supervisor._connection_changed(True)
    supervisor._connection_changed(True)
    assert len(probes) == 1
    respond(initial)
    assert len(starts) == 1 and not setup.view.model_button.isEnabled()
    command, options = starts[0]
    assert "-File" in command and "-Command" not in command
    assert command[command.index("-File") + 1].endswith("setup_ollama_windows.ps1")
    assert command[-4:] == ["-Model", MODEL, "-Endpoint", ENDPOINT]
    assert options["creationflags"] == 0x08000000 and not options.get("shell")
    assert not any(key.upper() == "PSMODULEPATH" for key in options["env"])
    assert "AI 준비 중" in setup.window.search.connection_button.text()
    supervisor._connection_changed(False)
    child.returncode = exit_code
    setup._poll_helper()
    assert len(probes) == 1
    assert "Backend 연결 확인" in setup.view.model_status.text()
    if exit_code:
        assert f"종료 코드 {exit_code}" in setup.view.model_status.text()
    supervisor._connection_changed(True)
    assert len(probes) == 2
    respond("ready")
    supervisor._connection_changed(True)
    assert len(probes) == 2 and len(starts) == 1
    assert "사용 가능" in setup.view.model_status.text() and setup.view.model_button.isEnabled()
    assert setup.view.model_button.text() == "AI 모델 확인" and "종료 코드" not in setup.view.model_status.text()


def test_ready_server_and_failed_setup_retry(desktop):
    """이미 설치된 모델은 건너뛰고 실패 뒤에는 사용자가 누른 재시도만 새로 시작한다."""
    supervisor, setup, probes, starts, child, respond = desktop
    supervisor._connection_changed(True)
    respond("ready")
    assert starts == []
    setup.view.model_button.click()
    respond("missing")
    child.returncode = 1
    setup._poll_helper()
    assert setup.phase == "verifying" and not setup.view.model_button.isEnabled()
    respond("missing")
    assert "종료 코드 1" in setup.view.model_status.text() and setup.view.model_button.text() == "AI 준비 재시도"
    supervisor._connection_changed(True)
    assert len(starts) == 1 and len(probes) == 3
    setup.view.model_button.click()
    respond("missing")
    assert len(starts) == 2
    child.returncode = 0
    setup._poll_helper()
    respond("missing")
    assert len(starts) == 2 and "미설치" in setup.view.model_status.text()


def test_reconnection_after_failed_verification_recovers_without_another_setup(desktop):
    """실패를 이미 안내했어도 다시 연결하면 최신 가용 상태만 확인하고 도구를 반복 실행하지 않는다."""
    supervisor, setup, probes, starts, child, respond = desktop
    supervisor._connection_changed(True)
    respond("missing")
    child.returncode = 1
    setup._poll_helper()
    setup.view.model_client._failed("timeout", 0)
    assert "시간이 초과" in setup.view.model_status.text() and "종료 코드 1" in setup.view.model_status.text()
    supervisor._connection_changed(False)
    supervisor._connection_changed(True)
    supervisor._connection_changed(True)
    assert len(probes) == 3 and len(starts) == 1
    respond("ready")
    assert "사용 가능" in setup.view.model_status.text() and "종료 코드" not in setup.view.model_status.text()
    assert setup.window.search.connection_button.text() == "연결됨"


@pytest.mark.parametrize("model,endpoint", [
    (MODEL, None), (MODEL, "http://example.test:11434"), (MODEL, "http://localhost:11434/api"),
    (MODEL, "http://user@127.0.0.1:11434"), ("-File", ENDPOINT), ("sample;whoami", ENDPOINT),
    ("sample/../model", ENDPOINT),
])
def test_only_validated_server_and_model_can_launch(desktop, model, endpoint):
    """구형 서버·외부 주소·명령으로 해석될 수 있는 모델 이름에서 실행 파일을 시작하지 않는다."""
    supervisor, setup, _, starts, _, respond = desktop
    supervisor._connection_changed(True)
    respond("missing", model=model, endpoint=endpoint)
    assert starts == [] and setup.view.model_button.isEnabled()


def test_packaged_setup_requires_script_beside_executable(tmp_path, monkeypatch):
    """압축 해제된 EXE 옆의 스크립트만 사용하고 배포 누락을 설치 실행 전에 발견한다."""
    monkeypatch.setattr(ollama_setup.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ollama_setup.sys, "executable", str(tmp_path / "강써치-Client.exe"))
    monkeypatch.setenv("SystemRoot", "C:/Windows")
    with pytest.raises(FileNotFoundError):
        ollama_setup.setup_command(MODEL, ENDPOINT)
    script = tmp_path / "setup_ollama_windows.ps1"
    script.touch()
    command = ollama_setup.setup_command(MODEL, ENDPOINT)
    assert command[command.index("-File") + 1] == str(script)


def test_unavailable_status_api_preserves_backend_connection(desktop):
    """구버전 Backend에서 모델 확인 API 오류를 설치 필요로 판단하지 않는다."""
    supervisor, setup, _, starts, _, _ = desktop
    supervisor._connection_changed(True)
    setup.view.model_client._failed("http", 404)
    assert setup.online and starts == [] and setup.view.model_button.isEnabled()
    assert "최신 강써치" in setup.view.model_status.text()


def test_successful_retry_preserves_bounded_failed_log(desktop, tmp_path, monkeypatch):
    """실패한 준비 도구의 마지막 출력은 재시도 후 실제 모델을 쓸 수 있게 돼도 보관한다."""
    supervisor, setup, _, _, child, respond = desktop
    path = tmp_path / ".contexttrace" / "ollama-setup.log"
    content = b"A" * (ollama_setup._MAX_SETUP_LOG_BYTES + 200) + b"setup failed"
    outputs = []

    def run_process(command, **options):
        log = options["stdout"]
        assert log.name == str(path) and log.tell() == 0
        assert options["stderr"] == ollama_setup.subprocess.STDOUT
        log.write(b"setup recovered" if outputs else content)
        outputs.append(log)
        return child

    monkeypatch.setattr(ollama_setup.subprocess, "Popen", run_process)
    supervisor._connection_changed(True)
    respond("missing")
    assert outputs[0].closed
    child.returncode = 7
    setup._poll_helper()
    respond("missing")
    assert path.read_bytes() == content[-ollama_setup._MAX_SETUP_LOG_BYTES:]
    assert str(path) in setup.view.model_status.text() and "종료 코드 7" in setup.view.model_status.text()
    setup.view.model_button.click()
    respond("missing")
    # 도구의 종료 코드가 다시 비정상이어도 Backend에서 준비 완료를 확인하면 사용 가능하다.
    setup._poll_helper()
    respond("ready")
    assert len(outputs) == 2 and path.read_bytes() == b"setup recovered"
    assert path.with_name("ollama-setup.previous.log").read_bytes() == content[-ollama_setup._MAX_SETUP_LOG_BYTES:]
    assert "사용 가능" in setup.view.model_status.text() and "종료 코드" not in setup.view.model_status.text()
    assert setup.view.model_button.text() == "AI 모델 확인"


def test_diagnostics_permission_failure_does_not_block_setup(desktop, tmp_path):
    """로그 폴더가 파일에 가려져도 설치를 실행하고 열 수 없는 로그 경로를 표시하지 않는다."""
    supervisor, setup, _, starts, child, respond = desktop
    (tmp_path / ".contexttrace").write_text("fixture", encoding="utf-8")
    supervisor._connection_changed(True)
    respond("missing")
    assert starts[0][1]["stdout"] == ollama_setup.subprocess.DEVNULL
    child.returncode = 1
    setup._poll_helper()
    respond("unreachable")
    assert "종료 코드 1" in setup.view.model_status.text() and "설치 로그" not in setup.view.model_status.text()

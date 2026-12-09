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
def test_prepares_once_and_rechecks_after_reconnect(desktop, initial):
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
    child.returncode = 0
    setup._poll_helper()
    assert len(probes) == 1
    supervisor._connection_changed(True)
    assert len(probes) == 2
    respond("ready")
    supervisor._connection_changed(True)
    assert len(probes) == 2 and len(starts) == 1
    assert "사용 가능" in setup.view.model_status.text() and setup.view.model_button.isEnabled()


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
    assert "실패" in setup.view.model_status.text() and setup.view.model_button.text() == "AI 준비 재시도"
    supervisor._connection_changed(True)
    assert len(starts) == 1 and len(probes) == 2
    setup.view.model_button.click()
    respond("missing")
    assert len(starts) == 2
    child.returncode = 0
    setup._poll_helper()
    respond("missing")
    assert len(starts) == 2 and "확인할 수 없습니다" in setup.view.model_status.text()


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


def test_failed_helper_keeps_bounded_diagnostics_and_replaces_previous_log(desktop, tmp_path, monkeypatch):
    """실제 자식에게 전달될 출력 파일에 쓴 마지막 오류를 남기고 새 시도마다 파일을 비운다."""
    supervisor, setup, _, _, child, respond = desktop
    path = tmp_path / ".contexttrace" / "ollama-setup.log"
    content = b"A" * (ollama_setup._MAX_SETUP_LOG_BYTES + 200) + b"setup failed"
    outputs = []

    def failing_process(command, **options):
        log = options["stdout"]
        assert log.name == str(path) and log.tell() == 0
        assert options["stderr"] == ollama_setup.subprocess.STDOUT
        log.write(content)
        outputs.append(log)
        return child

    monkeypatch.setattr(ollama_setup.subprocess, "Popen", failing_process)
    supervisor._connection_changed(True)
    respond("missing")
    assert outputs[0].closed
    child.returncode = 7
    setup._poll_helper()
    assert path.read_bytes() == content[-ollama_setup._MAX_SETUP_LOG_BYTES:]
    assert str(path) in setup.view.model_status.text() and "종료 코드 7" in setup.view.model_status.text()
    setup.view.model_button.click()
    respond("missing")
    assert len(outputs) == 2 and path.read_bytes() == content


def test_diagnostics_permission_failure_does_not_block_setup(desktop, tmp_path):
    """로그 폴더가 파일에 가려져도 설치를 실행하고 열 수 없는 로그 경로를 표시하지 않는다."""
    supervisor, setup, _, starts, child, respond = desktop
    (tmp_path / ".contexttrace").write_text("fixture", encoding="utf-8")
    supervisor._connection_changed(True)
    respond("missing")
    assert starts[0][1]["stdout"] == ollama_setup.subprocess.DEVNULL
    child.returncode = 1
    setup._poll_helper()
    assert "종료 코드 1" in setup.view.model_status.text() and "설치 로그" not in setup.view.model_status.text()

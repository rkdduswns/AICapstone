"""Windows 일반 실행에서 Backend가 사용하는 로컬 답변 모델을 비동기로 준비한다."""

import os
import re
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QTimer

from shared.rag import normalize_ollama_endpoint

_MODEL_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_MODEL = re.compile(rf"(?:{_MODEL_PART}/)*{_MODEL_PART}(?::{_MODEL_PART})?")
_MAX_SETUP_LOG_BYTES = 64 * 1024


def setup_command(model: str, endpoint: object) -> list[str]:
    """확인된 루프백 주소와 모델 식별자만 배포본 옆의 스크립트에 개별 인자로 준다."""
    if not isinstance(model, str) or len(model) > 255 or not _MODEL.fullmatch(model):
        raise ValueError("Invalid model identifier")
    endpoint = normalize_ollama_endpoint(endpoint)
    root = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[2] / "tools"
    script = root / "setup_ollama_windows.ps1"
    if not script.is_file():
        raise FileNotFoundError(script)
    system_root = os.environ.get("SystemRoot")
    if not system_root:
        raise FileNotFoundError("Windows PowerShell")
    powershell = Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return [str(powershell), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
            "-ExecutionPolicy", "Bypass", "-File", str(script), "-Model", model, "-Endpoint", endpoint]


class OllamaSetup(QObject):
    """최초 연결·수동 재시도마다 상태부터 확인하고, 준비 종료 후 같은 서버로 검증한다."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.view = window.management
        self.online = False
        self.phase = "new"
        self.helper = None
        self.helper_exit_code: int | None = None
        self.log_path: Path | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self._poll_helper)
        self.view.model_client.result.connect(self._checked)
        self.view.model_button.clicked.disconnect(self.view._check_model)
        self.view.model_button.clicked.connect(self.retry)
        self.view.model_button.setEnabled(False)

    def connection_changed(self, connected: bool) -> None:
        """재연결 시 진행 중인 설치를 재사용하고 아직 끝나지 않은 확인만 재개한다."""
        was_online = self.online
        self.online = connected
        if not connected:
            self.view.model_client.close()
            if self.phase in ("checking", "verifying"):
                self.phase = "new" if self.phase == "checking" else "verify"
            self.view.model_button.setEnabled(False)
        elif self.phase in ("new", "verify"):
            self._check(self.phase == "verify")
        elif self.phase == "done" and not was_online:
            # 연결을 잃은 사이 사용자가 모델을 준비했을 수도 있다. 상태만 확인한다.
            self._check(True)
        else:
            self.view.model_button.setEnabled(self.phase == "done")
            if self.phase == "installing":
                self.window.search.connection_button.setText("연결됨 · AI 준비 중")

    def retry(self) -> None:
        """준비 작업이 끝난 뒤 사용자가 같은 버튼을 눌러 현재 상태부터 확인한다."""
        if self.online and self.phase == "done":
            self._check(False)

    def _check(self, verify: bool) -> None:
        """다운로드와 분리된 짧은 HTTP 조회로 이미 준비된 모델을 건너뛴다."""
        self.phase = "verifying" if verify else "checking"
        self.view.model_button.setText("AI 모델 확인")
        self.view._check_model()

    def _checked(self, message: str) -> None:
        """모델이 필요한 응답에서만 설치를 시작하고 설치 직후 확인 실패는 재시도로 남긴다."""
        if self.phase not in ("checking", "verifying"):
            return
        details = self.view.model_client.details
        if self.phase == "verifying" or details is None or details[0] not in ("missing", "unreachable"):
            # 종료 코드는 도구의 결과다. 실제 사용 가능 여부는 Backend의 모델 조회가 결정한다.
            self._finish(message, retry=not details or details[0] != "ready")
            return
        state, model, endpoint = details
        if endpoint is None:
            self._finish(message, retry=True)
            return
        try:
            command = setup_command(model, endpoint)
            self._start_helper(command)
        except ValueError:
            self._finish("모델 또는 로컬 서버 주소를 확인할 수 없습니다. Backend 설정을 확인해 주세요.", retry=True)
            return
        except OSError:
            self._finish("Ollama 준비를 시작할 수 없습니다. 강써치의 설치 파일을 확인해 주세요.", retry=True)
            return
        self.helper_exit_code = None
        self.phase = "installing"
        label = f"{model} 모델 다운로드 중…" if state == "missing" else f"Ollama 및 {model} 모델 준비 중…"
        self.view.model_status.setText(label)
        self.view.model_button.setEnabled(False)
        self.window.search.connection_button.setText("연결됨 · AI 준비 중")
        self.window.search.connection_button.setToolTip(label + " 현재 작업·연결에서 상태를 확인할 수 있습니다.")
        self.timer.start()

    def _start_helper(self, command):
        """설치 도우미의 출력만 파일로 보내고, 로그를 열 수 없어도 모델 준비를 진행한다."""
        log = None
        try:
            path = Path.home() / ".contexttrace" / "ollama-setup.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            # 재시도 성공으로 직전 실패 원인이 사라지지 않도록 최신 두 번의 출력을 보관한다.
            if path.is_file():
                path.replace(path.with_name("ollama-setup.previous.log"))
            log = path.open("xb")
            self.log_path = path
        except OSError:
            self.log_path = None
        try:
            # Windows PowerShell이 실행 주체의 pwsh 7 모듈 대신 자체 기본 경로를 구성하게 한다.
            env = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
            self.helper = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log or subprocess.DEVNULL,
                                           stderr=subprocess.STDOUT, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            # 자식이 가진 출력 핸들은 독립적이므로 앱이 먼저 닫혀도 메시지를 기록할 수 있다.
            if log is not None:
                log.close()

    def _poll_helper(self):
        """도구 종료 후 Backend의 실제 모델을 확인하며 오프라인이면 재연결까지 기다린다."""
        result = self.helper.poll()
        if result is None:
            return
        self.timer.stop()
        self.helper = None
        self.helper_exit_code = result
        if self.log_path is not None:
            try:
                with self.log_path.open("r+b") as log:
                    if log.seek(0, os.SEEK_END) > _MAX_SETUP_LOG_BYTES:
                        log.seek(-_MAX_SETUP_LOG_BYTES, os.SEEK_END)
                        tail = log.read(_MAX_SETUP_LOG_BYTES)
                        log.seek(0)
                        log.write(tail)
                        log.truncate()
            except OSError:
                # 로그 정리 실패가 실행 결과나 모델 상태를 바꾸지는 않는다.
                pass
        if self.online:
            self._check(True)
        else:
            self.phase = "verify"
            self.view.model_status.setText(self._with_diagnostics(
                "Ollama 준비 도구가 종료됐습니다. Backend 연결 확인을 누르면 모델 상태를 확인합니다."
            ))

    def _with_diagnostics(self, message: str) -> str:
        """확인 대기나 실패를 표시할 때는 마지막 준비 시도에서 확인한 진단만 덧붙인다."""
        if self.helper_exit_code:
            message += f" 직전 준비 도구 종료 코드 {self.helper_exit_code}."
        if self.log_path is not None:
            message += f" 설치 로그 · {self.log_path}"
        return message

    def _finish(self, message: str, *, retry: bool):
        """사용자에게 실제 확인 결과를 표시하며 실패 뒤 자동 설치를 반복하지 않는다."""
        self.phase = "done"
        if retry:
            message = self._with_diagnostics(message)
        else:
            self.helper_exit_code = None
            self.log_path = None
        self.view.model_status.setText(message)
        self.view.model_button.setText("AI 준비 재시도" if retry else "AI 모델 확인")
        self.view.model_button.setEnabled(self.online)
        if self.online:
            self.window.search.connection_button.setText("연결됨 · AI 확인 필요" if retry else "연결됨")
        self.window.search.connection_button.setToolTip(message + " 현재 작업·연결에서 자세히 확인할 수 있습니다.")

    def close(self):
        """앱의 상태 감시를 종료한다. 사용자 계정의 설치나 모델 다운로드는 계속 마칠 수 있다."""
        self.timer.stop()
        self.view.model_client.close()
        self.online = False

    def detach(self, connected: bool) -> None:
        """자동 준비를 끄면 설치 재시도 버튼을 원래의 읽기 전용 모델 확인으로 되돌린다."""
        self.phase = "done"
        self.close()
        self.view.model_client.result.disconnect(self._checked)
        self.view.model_button.clicked.disconnect(self.retry)
        self.view.model_button.clicked.connect(self.view._check_model)
        self.view.model_button.setText("AI 모델 확인")
        self.view.model_button.setEnabled(connected)

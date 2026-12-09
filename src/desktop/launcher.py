"""단일 실행 파일의 화면과 소유 Backend 프로세스 수명을 비동기로 연결한다."""

import getpass
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QEventLoop,
    QLockFile,
    QObject,
    QStandardPaths,
    QTimer,
    Signal,
)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from client.backend_client import read_version
from client.json_request import JsonRequest
from desktop.ollama_setup import OllamaSetup
from desktop.windows_control import WindowsStopSignal

_REQUEST_TYPE = JsonRequest
_SETUP_FRAME = b"setup\n"
_SETUP_ACK = b"opened\n"


def _lock_path(port: int) -> str:
    """같은 사용자·포트의 화면만 중복 실행을 막고 작업 자료나 표시 설정은 저장하지 않는다."""
    user = hashlib.sha256(getpass.getuser().encode("utf-8")).hexdigest()[:16]
    directory = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.TempLocation)
    return str(Path(directory) / f"gangsearch-desktop-{user}-{port}.lock")


def worker_command(port: int, stop_event: str, db_path: Path | None = None, *,
                   pause_new_database: bool = False) -> list[str]:
    """배포본은 옆의 Backend EXE, 소스 실행은 같은 Python의 backend 모듈을 쓴다."""
    command = ([str(Path(sys.executable).with_name("강써치-Backend.exe"))]
               if getattr(sys, "frozen", False) else [sys.executable, "-m", "backend"])
    command += ["--backend-worker", "--port", str(port), "--owner-pid", str(os.getpid()),
                "--stop-event", stop_event]
    if db_path is not None:
        command += ["--db-path", str(db_path)]
    if pause_new_database:
        command.append("--pause-new-database")
    return command


class BackendSupervisor(QObject):
    """기존 서비스는 조회만 하고 직접 시작한 프로세스만 정상 종료·강제 정리한다."""

    setup_activated = Signal()

    def __init__(self, window, port: int, db_path: Path | None = None, *,
                 prepare_ollama: bool = False, setup_requested: bool = False) -> None:
        """화면을 먼저 표시한 뒤 준비 상태를 확인하며 창 종료와 중복 실행을 감시한다."""
        super().__init__(window)
        self.window = window
        self.port = port
        self.db_path = db_path
        self.state = "new"
        self._setup_requested = setup_requested
        self._connected = False
        self.process: subprocess.Popen | None = None
        self.ollama = OllamaSetup(window) if prepare_ollama and not setup_requested else None
        self.control: WindowsStopSignal | None = None
        self.shutdown_clean = True
        self._locked = False
        self._deadline = 0.0
        self._original_check = window.management.check
        self.lock = QLockFile(_lock_path(port))
        self.lock.setStaleLockTime(0)
        self.probe = JsonRequest(port, self)
        self.probe.timer.setInterval(1000)
        self.probe.received.connect(self._health_received)
        self.probe.failed.connect(self._health_failed)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(250)
        self.poll_timer.timeout.connect(self._tick)
        self.socket_name = Path(_lock_path(port)).stem
        self.activation = QLocalServer(self)
        self.activation.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.activation.newConnection.connect(self._activate_existing)
        self.upgrade_timer = QTimer(self)
        self.upgrade_timer.setInterval(1200)
        self.upgrade_timer.timeout.connect(self._resume_install)
        application = QApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self.stop)
        # F5와 메뉴도 준비 전에는 우회 연결을 만들지 않는다. 버튼의 기존 슬롯도 같은 경계로 모은다.
        window.management.check = self._request_check
        window.management.button.clicked.disconnect(self._original_check)
        window.management.button.clicked.connect(self._request_check)
        window.management.backend.connection_changed.connect(self._connection_changed)

    @property
    def owns_backend(self) -> bool:
        """외부 서버를 프로세스 정리 대상으로 오인하지 않도록 소유 여부를 노출한다."""
        return self.process is not None

    def start(self) -> None:
        """중복 화면을 차단하고 현재 포트의 서비스부터 읽기 전용으로 확인한다."""
        if self.state != "new":
            return
        if not self.lock.tryLock(0):
            if self.lock.error() == QLockFile.LockError.LockFailedError:
                signal = QLocalSocket(self)
                signal.connectToServer(self.socket_name)
                connected = signal.waitForConnected(750)
                if self._setup_requested:
                    if connected:
                        self._forward_setup(signal)
                    else:
                        self._wait_for_previous()
                    return
                if not connected:
                    QMessageBox.information(self.window, "강써치", "강써치가 이미 실행 중입니다. 트레이에서 열어 주세요.")
                signal.disconnectFromServer()
                QTimer.singleShot(0, QApplication.instance().quit)
            else:
                self._fail("실행 상태를 확인할 수 없습니다. 임시 폴더의 쓰기 권한을 확인해 주세요.")
            return
        self._locked = True
        self.activation.listen(self.socket_name)
        self._probe_port()

    def _forward_setup(self, peer):
        """기존 앱에서 설정 창을 열었다는 확인이 올 때만 설치 실행을 끝낸다."""
        self.state = "forwarding_setup"
        timer = QTimer(peer)
        timer.setSingleShot(True)

        def check():
            if self.state != "forwarding_setup":
                return
            if peer.canReadLine() and bytes(peer.readLine(32)) == _SETUP_ACK:
                self.state = "forwarded"
                timer.stop()
                peer.disconnectFromServer()
                QTimer.singleShot(0, QApplication.instance().quit)
            elif peer.state() == QLocalSocket.LocalSocketState.UnconnectedState:
                self._wait_for_previous()

        timer.timeout.connect(self._wait_for_previous)
        peer.setReadBufferSize(32)
        peer.readyRead.connect(check)
        peer.disconnected.connect(check)
        timer.start(1800)
        peer.write(_SETUP_FRAME)
        peer.flush()
        check()

    def _wait_for_previous(self):
        """설정 명령을 모르는 이전 버전은 사용자가 트레이에서 종료할 때까지 기다린다."""
        if self.state not in {"new", "forwarding_setup"}:
            return
        self.state = "waiting_previous"
        self._show_status("이전 버전 종료 대기", "트레이에서 이전 강써치를 종료하면 통합 설정을 이어갑니다.", busy=True)
        self.window.search.show_request_error("트레이에서 이전 강써치의 ‘강써치 종료’를 누르면 통합 설정을 이어갑니다.")
        self.upgrade_timer.start()

    def _resume_install(self):
        """이전 인스턴스의 잠금이 해제된 뒤에만 새 서버를 확인하고 동의 화면을 연다."""
        if self.state == "waiting_previous" and self.lock.tryLock(0):
            self.upgrade_timer.stop()
            self._locked = True
            self.activation.listen(self.socket_name)
            self._probe_port()
            self.setup_activated.emit()

    def _probe_port(self) -> None:
        """처음 시작할 때와 재연결할 때 모두 포트의 현재 소유 관계부터 다시 확인한다."""
        self.state = "probing"
        self._show_status("서버 확인 중", "실행 중인 서버가 있는지 확인하고 있습니다.", busy=True)
        self.probe.get("/health")

    def _activate_existing(self) -> None:
        """기존 클라이언트의 빈 연결도 창을 복원하고, 설치 실행은 설정 화면을 요청한다."""
        while self.activation.hasPendingConnections():
            socket = self.activation.nextPendingConnection()
            self.window.restore_window()
            self._read_activation(socket)

    def _read_activation(self, socket: QLocalSocket) -> None:
        """사용자 전용 소켓에서 한 줄만 처리하며 부분 수신과 빈 구버전 요청을 허용한다."""
        socket.setReadBufferSize(len(_SETUP_FRAME) + 1)
        deadline = QTimer(socket)
        deadline.setSingleShot(True)
        deadline.timeout.connect(socket.abort)
        deadline.start(1000)

        def receive():
            if socket.canReadLine() or socket.bytesAvailable() > len(_SETUP_FRAME):
                setup = bytes(socket.readAll()) == _SETUP_FRAME
                if setup:
                    socket.write(_SETUP_ACK)
                    socket.flush()
                    self.setup_activated.emit()
                if isinstance(socket, QLocalSocket):
                    socket.disconnectFromServer()
                else:
                    socket.close()

        socket.readyRead.connect(receive)
        socket.disconnected.connect(receive)
        socket.disconnected.connect(socket.deleteLater)
        if socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            socket.deleteLater()
        receive()

    def _request_check(self, _checked: bool = False) -> None:
        """재시도도 단일 실행 잠금과 지정 DB·소유 서버 검증을 그대로 거친다."""
        if self.state == "failed":
            if self.process is not None and self.process.poll() is None:
                self._show_status("서버 종료 대기", "이전 서버가 종료된 뒤 연결 확인을 눌러 주세요.", busy=False)
            elif self._locked:
                self.process = None
                self._probe_port()
            else:
                self.state = "new"
                self.start()
        elif self.state == "ready_external":
            self._original_check()
        elif self.state == "ready_owned":
            if (self.process is not None and self.process.poll() is None
                    and self.control is not None and self.control.is_ready()):
                self._original_check()
            else:
                self._fail("서버가 종료되었습니다. 연결 확인을 눌러 다시 시작해 주세요.")

    def _connection_changed(self, connected: bool) -> None:
        """사용할 수 있는 서버에서만 답변 모델 준비를 시작하고 연결 실패는 별도로 표시한다."""
        if not connected and self.state == "ready_external":
            self.state = "failed"
            self.window.management.button.setEnabled(True)
        self._connected = connected and self.state in {"ready_external", "ready_owned"}
        if self.ollama is not None:
            self.ollama.connection_changed(self._connected)

    def configure_ollama(self, enabled: bool) -> None:
        """설정 화면의 선택을 현재 연결에도 적용하고 이미 실행 중인 외부 서비스는 계속 둔다."""
        if enabled and self.ollama is None:
            self.ollama = OllamaSetup(self.window)
            if self._connected:
                self.ollama.connection_changed(True)
        elif not enabled and self.ollama is not None:
            self.ollama.detach(self._connected)
            self.ollama.deleteLater()
            self.ollama = None

    def _health_received(self, payload: bytes) -> None:
        """같은 API의 엄격한 식별 검증을 사용하고 준비 신호가 없는 worker는 신뢰하지 않는다."""
        if self.state not in {"probing", "starting"}:
            return
        try:
            read_version(payload)
        except (ValueError, UnicodeDecodeError):
            self._fail("연결 포트를 다른 프로그램이 사용 중이거나 서버 버전이 맞지 않습니다.")
            return
        if self.state == "probing":
            if self.db_path is not None:
                self._fail("이 포트에 이미 서버가 실행 중입니다. 지정한 데이터 경로를 사용하려면 "
                           "기존 서버를 종료한 뒤 연결 확인을 눌러 주세요.")
                return
            self._ready(owned=False)
        elif (self.process is not None and self.process.poll() is None
              and self.control is not None and self.control.is_ready()):
            self._ready(owned=True)

    def _health_failed(self, reason: str, _status: int) -> None:
        """비어 있는 포트에서만 시작을 시도하고 점유·비호환 응답을 임의 포트로 우회하지 않는다."""
        if self.state == "probing":
            if reason in {"network", "timeout"}:
                # Windows의 연결 거부보다 Qt 제한 시간이 먼저 끝날 수 있다.
                # 실제 포트 선점 여부는 worker가 DB를 열기 전에 배타적 bind로 다시 확인한다.
                self._spawn()
            else:
                self._fail("연결 포트의 응답을 확인하지 못했습니다. 이미 실행 중인 프로그램과 "
                           "포트 설정을 확인한 뒤 연결 확인을 눌러 주세요.")
        elif self.state == "starting" and reason not in {"network", "timeout"}:
            self._fail("시작한 서버의 응답이 맞지 않습니다. 포트와 설치 파일을 확인해 주세요.")

    def _spawn(self) -> None:
        """숨김 프로세스로 Backend를 실행하고 정상 종료용 소유 채널을 함께 전달한다."""
        if self.state != "probing":
            return
        try:
            self.control = WindowsStopSignal()
            environment = dict(os.environ)
            # 서로 독립된 두 EXE가 상대의 압축 해제 폴더를 재사용하지 않게 한다.
            environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            self.process = subprocess.Popen(
                worker_command(self.port, self.control.name, self.db_path,
                               pause_new_database=self._setup_requested),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, RuntimeError):
            self._fail("서버를 시작하지 못했습니다. 설치 파일과 실행 권한을 확인한 뒤 연결 확인을 눌러 주세요.")
            return
        self.state = "starting"
        self._deadline = time.monotonic() + 60.0
        self._show_status("서버 시작 중", "서버가 준비되면 자동으로 연결합니다.", busy=True)
        self.poll_timer.start()

    def _tick(self) -> None:
        """소유 worker의 종료와 준비 상태를 살피며 HTTP 응답을 기다리는 동안 UI를 막지 않는다."""
        if self.state not in {"starting", "ready_owned"}:
            return
        return_code = self.process.poll()
        if return_code is not None:
            message = ("연결 포트를 다른 프로그램이 사용 중입니다. 포트 설정을 확인해 주세요."
                       if return_code == 2 else "서버가 종료되었습니다. 연결 확인을 눌러 다시 시작해 주세요.")
            self._fail(message)
        elif self.state == "starting":
            if time.monotonic() >= self._deadline:
                self._fail("서버 시작 시간이 초과되었습니다. 연결 확인을 눌러 다시 시도해 주세요.")
            elif self.control.is_ready() and self.probe.reply is None:
                self.probe.get("/health")
        elif not self.control.is_ready():
            self._fail("서버가 중지되었습니다. 연결 확인을 눌러 다시 시작해 주세요.")

    def _ready(self, *, owned: bool) -> None:
        """검증된 준비 상태에서만 기존 Client 연결 흐름과 현재 작업·보호 조회를 시작한다."""
        self.state = "ready_owned" if owned else "ready_external"
        self.probe.close()
        if not owned:
            self.poll_timer.stop()
        self.window.search.connection_button.setToolTip(
            "Backend 연결 상태입니다. 검색·답변 모델의 준비 상태는 각 요청에서 확인합니다.")
        self.window.management.button.setEnabled(True)
        self._original_check()

    def _show_status(self, title: str, message: str, *, busy: bool) -> None:
        """시작·실패 이유를 같은 창에서 보여 주고 내부 실행 인자나 파일 경로는 노출하지 않는다."""
        self.window.management.status.setText(f"{title} — {message}")
        self.window.search.connection_button.setText(title)
        self.window.search.connection_button.setToolTip(message + " 현재 작업과 연결 설정을 엽니다.")
        self.window.management.button.setEnabled(not busy)

    def _fail(self, message: str) -> None:
        """실패는 한 번만 표시하고 이전 연결·기록 가능 상태와 소유 worker를 함께 무효화한다."""
        if self.state in {"cleaning_up", "failed", "stopped"}:
            return
        self.state = "cleaning_up"
        self.poll_timer.stop()
        self.probe.close()
        self._close_client_connections()
        if self.state == "stopped":
            return
        self._stop_owned()
        self.state = "failed"
        # 기존 진단도 실패 JSON을 기록하도록 동일한 연결 실패 신호를 전달한다.
        self.window.management.backend.connection_changed.emit(False)
        if self.state == "failed":
            self._show_status("서버 연결 실패", message, busy=False)

    def _stop_owned(self) -> None:
        """자신이 시작한 프로세스에 정상 종료를 먼저 요청하고 응답하지 않을 때만 정리한다."""
        process = self.process
        if self.control is not None:
            try:
                self.control.request_stop()
            except OSError:
                self.shutdown_clean = False
        if process is not None:
            try:
                if process.wait(timeout=8) != 0:
                    self.shutdown_clean = False
            except subprocess.TimeoutExpired:
                self.shutdown_clean = False
                # Popen이 보유한 자신의 프로세스만 대상으로 하며 외부 서버 PID를 검색하지 않는다.
                if os.name == "nt" and process.poll() is None:
                    try:
                        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                       capture_output=True, check=False,
                                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=3)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                if process.poll() is None:
                    try:
                        process.kill()
                    except OSError:
                        self.shutdown_clean = False
                try:
                    process.wait(timeout=2)
                except (OSError, subprocess.TimeoutExpired):
                    self.shutdown_clean = False
            except OSError:
                self.shutdown_clean = False
        if self.control is not None:
            self.control.close()
            self.control = None

    def _close_client_connections(self) -> None:
        """읽기 폴링과 Qt의 유휴 연결을 먼저 닫아 같은 포트로 정상 재실행할 수 있게 한다."""
        self.window.management.activity.stop()
        self.window.management.privacy.client.stop()
        for request in self.window.findChildren(_REQUEST_TYPE):
            request.close()
            request.manager.clearConnectionCache()
        # 큐에 남은 소켓 정리는 처리하되 종료 중 새 사용자 입력은 실행하지 않는다.
        QCoreApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 50)

    def stop(self) -> None:
        """창 닫힘·앱 종료가 겹쳐도 한 번만 소유 프로세스와 단일 실행 잠금을 정리한다."""
        if self.state == "stopped":
            return
        self.state = "stopped"
        self.upgrade_timer.stop()
        if self.ollama is not None:
            self.ollama.close()
        self.poll_timer.stop()
        self.probe.close()
        self._close_client_connections()
        self._stop_owned()
        if self._locked:
            self.activation.close()
            self.lock.unlock()
            self._locked = False

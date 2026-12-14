"""설치 직후 수집 동의, 브라우저 연결과 로컬 답변 모델을 함께 설정한다."""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

from PySide6.QtCore import QProcess, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from client.json_request import JsonRequest
from client.privacy_client import read_privacy
from shared.privacy import CLIPBOARD_SETTING_PATH, PAUSED_PATH, PRIVACY_PATH


def extension_folder() -> Path:
    """배포본과 개발 실행에 포함된 실제 브라우저 확장 폴더를 찾는다."""
    if getattr(sys, "frozen", False):
        return (Path(sys.executable).parent / "browser-extension").resolve()
    return Path(__file__).resolve().parents[1] / "browser" / "extension"


def unpacked_extension_id(directory: Path) -> str:
    """Chromium이 압축 해제 확장 ID를 만드는 방식으로 선택한 설치 경로에 연결을 한정한다."""
    # Chromium은 입력한 절대 경로의 대소문자와 Windows 짧은 폴더명을 그대로 해시한다.
    path = str(directory.absolute())
    if os.name == "nt":
        if len(path) > 1 and path[1] == ":":
            path = path[0].upper() + path[1:]
        data = path.encode("utf-16-le")
    else:
        data = os.fsencode(path)
    digits = hashlib.sha256(data).hexdigest()[:32]
    return digits.translate(str.maketrans("0123456789abcdef", "abcdefghijklmnop"))


def browser_profiles(browser: str) -> dict[str, str]:
    """설정 중에만 로컬 프로필 표시 이름과 폴더를 조회하고 마지막 사용 항목부터 나열한다."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return {}
    vendor = {"Chrome": "Google/Chrome", "Edge": "Microsoft/Edge"}[browser]
    root = Path(local) / vendor / "User Data"
    try:
        profile = json.loads((root / "Local State").read_bytes())["profile"]
        entries = profile["info_cache"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return {}
    if not isinstance(entries, dict):
        return {}
    result = {}
    for folder in sorted(entries, key=lambda key: key != profile.get("last_used")):
        # 표시 이름·메일 주소는 실행 인자로 넘기지 않는다. 삭제된 프로필도 새로 만들지 않는다.
        if not re.fullmatch(r"Default|Profile [0-9]+", folder) or not (root / folder / "Preferences").is_file():
            continue
        entry = entries[folder]
        if not isinstance(entry, dict) or entry.get("is_omitted_from_profile_list"):
            continue
        name = entry.get("name")
        result[folder] = name.strip() if isinstance(name, str) and name.strip() else folder
    return result


def open_setup_browser(browser: str, address: str, profile: str | None = None) -> bool:
    """지정한 프로필이 사라진 경우 다른 계정으로 연결 코드를 보내지 않는다."""
    import winreg

    arguments = [address]
    if profile is not None:
        if profile not in browser_profiles(browser):
            return False
        arguments.insert(0, f"--profile-directory={profile}")
    exe, subpath = {
        "Chrome": ("chrome.exe", "Google/Chrome/Application"),
        "Edge": ("msedge.exe", "Microsoft/Edge/Application"),
    }[browser]
    candidates = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}") as key:
                candidates.append(Path(winreg.QueryValueEx(key, "")[0].strip('"')))
        except OSError:
            pass
    for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if directory := os.environ.get(name):
            candidates.append(Path(directory) / subpath / exe)
    for path in candidates:
        if path.is_absolute() and path.name.casefold() == exe and path.is_file():
            if QProcess.startDetached(str(path), arguments)[0]:
                return True
    return False


class SetupDialog(QDialog):
    """백엔드가 확인한 설정만 완료로 표시하고 브라우저 권한 승인을 별도로 확인한다."""

    model_choice = Signal(bool)

    def __init__(self, port, settings, parent=None):
        super().__init__(parent)
        self.port, self.settings = port, settings
        self.setWindowTitle("강써치 통합 설정")
        self.setMinimumWidth(450)
        layout = QVBoxLayout(self)
        self.choices = QGroupBox("이 PC에서 사용할 기능")
        form = QVBoxLayout(self.choices)
        all_button = QPushButton("모두 선택")
        all_button.clicked.connect(self._select_all)
        form.addWidget(all_button)
        self.activity = QCheckBox("사용한 프로그램·창 제목과 확인된 파일 경로 기록")
        self.clipboard = QCheckBox("복사한 텍스트를 해당 작업에 저장")
        self.model = QCheckBox("AI 질문용 Ollama와 답변 모델 자동 설치·준비")
        self.model.setChecked(settings.value("ollama", True, type=bool))
        self.web = QComboBox()
        self.web.addItems(["브라우저 설정 유지", "모든 사이트의 URL 연결",
                           "모든 사이트의 URL과 화면에 보이는 본문 저장", "브라우저 전체 사이트 수집 끄기"])
        self.browser = QComboBox()
        self.browser.addItems(["Chrome", "Edge"])
        self.browser.setCurrentText(settings.value("browser", "Chrome"))
        for control in (self.activity, self.clipboard, self.model, QLabel("브라우저 수집 범위"), self.web):
            form.addWidget(control)
        browser_row = QHBoxLayout()
        browser_row.addWidget(self.browser)
        self.profile = QComboBox()
        self.profile.setAccessibleName("브라우저 프로필")
        self.profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.profile.setMinimumContentsLength(12)
        self.profile.hide()
        browser_row.addWidget(self.profile, 1)
        form.addLayout(browser_row)
        self.browser.currentTextChanged.connect(self._load_profiles)
        self.browser.setEnabled(False)
        self.web.currentIndexChanged.connect(lambda i: self.browser.setEnabled(i != 0))
        self.web.currentIndexChanged.connect(self._web_choice_changed)
        self.clipboard.clicked.connect(lambda checked: self.activity.setChecked(True) if checked else None)
        self.activity.clicked.connect(self._activity_choice_changed)
        layout.addWidget(self.choices)
        self.extension_help = QGroupBox("확장을 처음 등록하거나 설치 폴더가 바뀐 경우")
        help_layout = QVBoxLayout(self.extension_help)
        help_label = QLabel("브라우저와 프로필을 확인하고 ‘선택한 설정 적용’을 누르세요. 연결 탭을 열어 둔 채 "
                            "‘확장 관리’를 누르면 같은 프로필에서 관리 화면 또는 설치 안내가 열립니다. "
                            "ZIP 버전의 확장이 따로 등록돼 있으면 이전 확장을 꺼 주세요.")
        help_label.setWordWrap(True)
        help_layout.addWidget(help_label)
        row = QHBoxLayout()
        self.manage_button = QPushButton("확장 관리")
        copy = QPushButton("확장 폴더 경로 복사")
        self.manage_button.clicked.connect(self._open_manager)
        copy.clicked.connect(lambda: QApplication.clipboard().setText(str(extension_folder())))
        row.addWidget(self.manage_button)
        row.addWidget(copy)
        help_layout.addLayout(row)
        layout.addWidget(self.extension_help)
        self.extension_help.hide()
        self.web.currentIndexChanged.connect(lambda i: self.extension_help.setVisible(i != 0))
        self.status = QLabel("강써치 연결을 확인하고 있습니다.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.apply_button, self.close_button = QPushButton("선택한 설정 적용"), QPushButton("닫기")
        self.apply_button.clicked.connect(self._apply)
        self.close_button.clicked.connect(self.close)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        self.request = JsonRequest(port, self)
        self.request.received.connect(self._received)
        self.request.failed.connect(self._failed)
        self.poll = QTimer(self)
        self.poll.setSingleShot(True)
        self.poll.timeout.connect(self._poll)
        self.finished.connect(self._stop)
        self.mode = "closed"
        self.saved = None
        self.changes = []
        self.expected = {}

    def showEvent(self, event):
        """매번 현재 DB의 설정을 확인한 뒤에만 선택할 수 있게 한다."""
        super().showEvent(event)
        if self.mode == "closed":
            self._load_profiles()
            self.saved = None
            self.mode = "load"
            self._busy(True)
            self._poll()

    def _select_all(self):
        """웹 본문과 클립보드까지 사용자가 명시적으로 선택한다."""
        for box in (self.activity, self.clipboard, self.model):
            box.setChecked(True)
        self.web.setCurrentIndex(2)

    def _web_choice_changed(self, choice):
        """웹 연결을 명시적으로 켜면 그 페이지가 속할 작업도 기록한다."""
        if not choice or not self.profile.count():
            self._load_profiles()
        if choice in (1, 2):
            self.activity.setChecked(True)

    def _load_profiles(self):
        """브라우저 변경 시 목록을 갱신하고 연결 중에는 두 탭에서 같은 선택을 사용한다."""
        self.profile.clear()
        if self.web.currentIndex():
            for folder, name in browser_profiles(self.browser.currentText()).items():
                label = name if name == folder else f"{name} ({folder})"
                self.profile.addItem(label, folder)
        self.profile.setVisible(self.profile.count() > 1)

    def _activity_choice_changed(self, enabled):
        """작업 기록을 끈 경우 그 작업에 새로 붙일 브라우저·복사 항목 선택도 거둔다."""
        if not enabled:
            self.clipboard.setChecked(False)
            if self.web.currentIndex() in (1, 2):
                self.web.setCurrentIndex(0)

    def _open_manager(self):
        """내부 주소를 외부 실행 인자로 쓰지 않고 같은 프로필의 별도 탭에서 관리를 요청한다."""
        browser = self.browser.currentText()
        extension_id = unpacked_extension_id(extension_folder())
        address = f"http://127.0.0.1:{self.port}/browser/setup?extension={extension_id}&manager={browser.lower()}"
        if not open_setup_browser(browser, address, self.profile.currentData()):
            self.status.setText(f"{browser} 설치 경로와 프로필을 확인해 주세요. 연결 탭이 있는 창의 새 탭에서 "
                                f"{browser.lower()}://extensions/ 주소를 직접 열 수도 있습니다.")

    def _busy(self, busy):
        self.choices.setEnabled(not busy)
        self.apply_button.setEnabled(not busy)

    def _poll(self):
        """설정의 실제 상태만 조회하며 승인 요청이나 설정 변경을 재전송하지 않는다."""
        if self.mode == "load":
            self.request.get(PRIVACY_PATH)
        elif self.mode == "browser":
            self.request.get("/browser/setup/status", desktop=True)

    def _apply(self):
        """중지 요청은 먼저, 수집 시작은 세부 수집 항목을 반영한 뒤에 적용한다."""
        if self.saved is None:
            self.mode = "load"
            self._busy(True)
            self._poll()
            return
        self._busy(True)
        self.status.setText("선택한 설정을 적용하고 있습니다.")
        pause = (PAUSED_PATH, {"paused": not self.activity.isChecked()})
        clipboard = (CLIPBOARD_SETTING_PATH, {"clipboard_enabled": self.clipboard.isChecked()})
        ordered = (clipboard, pause) if self.activity.isChecked() else (pause, clipboard)
        self.changes = [(path, values) for path, values in ordered
                        if any(getattr(self.saved, key) != value for key, value in values.items())]
        self._apply_next()

    def _apply_next(self):
        """확인된 응답 후 다음 항목을 적용하고 모델·브라우저 준비를 시작한다."""
        if self.changes:
            self.mode = "write"
            path, self.expected = self.changes.pop(0)
            self.request.put(path, json.dumps(self.expected).encode())
            return
        self.model_choice.emit(self.model.isChecked())
        self.settings.setValue("ollama", self.model.isChecked())
        choice = self.web.currentIndex()
        if not choice:
            self._finish()
            return
        self.mode = "start"
        self.settings.setValue("browser", self.browser.currentText())
        self.request.post("/browser/setup/start", json.dumps({
            "collect_urls": choice in (1, 2), "collect_body": choice == 2,
            "extension_id": unpacked_extension_id(extension_folder()),
        }).encode())

    def _received(self, payload):
        """응답의 적용값, 일회용 코드 형식, 권한 승인 결과를 각각 확인한다."""
        try:
            if self.mode in ("load", "write"):
                self.saved = read_privacy(payload).settings
                if self.saved.clipboard_enabled is None:
                    raise ValueError
                if self.mode == "write":
                    if any(getattr(self.saved, k) != v for k, v in self.expected.items()):
                        raise ValueError
                    self._apply_next()
                else:
                    self.mode = "ready"
                    self.activity.setChecked(not self.saved.paused)
                    self.clipboard.setChecked(self.saved.clipboard_enabled)
                    self.status.setText("사용할 기능을 선택해 주세요.")
                    self._busy(False)
                return
            envelope = json.loads(payload)
            if envelope.get("ok") is not True or envelope["error"] is not None:
                raise ValueError
            data = envelope["data"]
            if self.mode == "start":
                code = data["code"]
                if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", code):
                    raise ValueError
                extension_id = unpacked_extension_id(extension_folder())
                address = f"http://127.0.0.1:{self.port}/browser/setup?extension={extension_id}#{code}"
                if not open_setup_browser(self.browser.currentText(), address, self.profile.currentData()):
                    self._problem("선택한 브라우저를 열 수 없습니다. 설치 경로와 프로필을 확인한 뒤 다시 적용해 주세요.")
                    self._load_profiles()
                    return
                self.status.setText("브라우저에 열린 강써치 연결 화면에서 선택한 권한을 승인해 주세요.")
                self.mode = "browser"
                self.poll.start(1200)
            elif self.mode == "browser":
                state = data["state"]
                if state == "complete":
                    self._finish()
                elif state in ("waiting", "claimed"):
                    self.poll.start(1200)
                else:
                    self._problem("브라우저 연결이 취소되었거나 만료됐습니다. 다시 적용해 주세요.")
        except (KeyError, ValueError, TypeError, AttributeError):
            self._problem("설정 응답을 확인할 수 없습니다. 설치된 강써치 버전을 확인해 주세요.")

    def _finish(self):
        """선택한 범위가 적용된 뒤에만 설치 완료를 기록한다."""
        self.settings.setValue("complete", True)
        self.settings.sync()
        self.mode = "ready"
        self._busy(False)
        self.close_button.setText("강써치 시작")
        self.status.setText("설정을 적용했습니다." + (" AI 모델 준비 상태는 ‘현재 작업·연결’에서 확인할 수 있습니다."
                                                if self.model.isChecked() else ""))

    def _problem(self, message):
        self.mode = "ready"
        self.status.setText(message)
        self._busy(False)

    def _failed(self, reason, status):
        """쓰기 실패를 숨기지 않고 사용자가 다시 확인할 수 있게 한다."""
        if self.mode == "load" and reason in ("network", "timeout"):
            self.status.setText("강써치 서버 연결을 기다리고 있습니다.")
            self.poll.start(1500)
            return
        if self.mode in {"start", "browser"} and status in {404, 405}:
            self._problem("이전 강써치 서버가 실행 중입니다. 이전 서버를 종료한 뒤 설치한 강써치를 다시 열어 주세요.")
            return
        if self.mode == "write":
            self.saved = None
        self._problem("설정 적용 상태를 확인할 수 없습니다. 강써치 서버를 확인한 뒤 다시 시도해 주세요.")

    def _stop(self, _result):
        """창이 닫히면 대기 중인 조회와 응답 처리를 정리한다."""
        self.poll.stop()
        self.request.close()
        self.mode = "closed"

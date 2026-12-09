"""사용자가 브라우저 확장을 설치하고 현재 로컬 서버와 연결할 때 필요한 경로를 표시한다."""

import os
import sys
from pathlib import Path

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QVBoxLayout

from shared.browser import browser_token_path


def show_browser_setup(parent, port: int) -> None:
    """선택기에 붙여 넣을 경로만 표시한다. 브라우저 연결 키의 내용은 열지 않는다."""
    dialog = QDialog(parent)
    dialog.setWindowTitle("브라우저 확장 연결")
    dialog.setMinimumWidth(420)
    layout = QVBoxLayout(dialog)
    extension = (Path(sys.executable).parent / "browser-extension" if getattr(sys, "frozen", False)
                 else Path(__file__).resolve().parents[1] / "browser" / "extension")

    def instruction(text: str) -> None:
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)

    def show_path(label: str, path: Path) -> None:
        field = QLineEdit(str(path))
        field.setReadOnly(True)
        field.setCursorPosition(0)
        row = QFormLayout()
        row.addRow(label, field)
        layout.addLayout(row)

    instruction("1. Chrome의 chrome://extensions 또는 Edge의 edge://extensions에서 개발자 모드를 "
                "켜고 ‘압축해제된 확장 프로그램 로드’로 아래 폴더를 선택하세요.")
    show_path("확장 폴더", extension)
    instruction(f"2. ‘강써치 페이지 연결’ 확장을 열고 포트를 {port}로 지정하세요.")
    explicit = os.environ.get("GANGSEARCH_BROWSER_TOKEN", os.environ.get("CONTEXTTRACE_BROWSER_TOKEN"))
    if explicit is None:
        instruction("‘연결 키 파일 선택’을 누르고 파일 이름 칸에 아래 경로를 붙여 넣으세요. "
                    "별도 서버에서 키를 지정했다면 그 키를 직접 입력하세요.")
        show_path("기본 연결 키 파일", browser_token_path())
    elif explicit:
        instruction("서버 실행 때 지정한 연결 토큰을 확장에 입력하세요.")
    else:
        instruction("브라우저 연결 토큰 환경 변수가 비어 있습니다. 해당 설정을 해제하고 "
                    "강써치를 다시 실행하면 기본 연결 키를 사용할 수 있습니다.")
    instruction("3. ‘연결 설정 저장’ 후 ‘모든 사이트 URL 자동 연결 켜기’를 선택하세요. "
                "본문을 AI 질문에 쓰려면 해당 사이트에서 본문 자동 저장도 켜세요.")
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()

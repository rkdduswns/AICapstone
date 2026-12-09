# 강써치 Windows 실행 파일

이 버전의 ZIP은 CPU 추론 런타임과 E5 모델을 포함한다. 폴더 전체를 추출하고 models 폴더를 두 EXE 옆에 둔다. 생성 답변을 사용할 PC에서는 함께 제공되는 `setup_ollama_windows.ps1`을 실행하면 Ollama 설치·서버 연결·`qwen2.5:3b` 모델 준비를 자동으로 확인한다. 자세한 범위는 [Phase 11–14 실행 안내](phase11-14-api-integration.md)를 따른다.

대상: Windows 10/11 x64. Client와 Backend는 서로 독립된 단일 EXE다.
표시명은 강써치이며 Python 배포 식별자는 `gangsearch`다. Python·pip 설치 없이 실행한다. 실행 안내와 현재 소스의 기능 범위는 빌드 커밋으로 구분한다.

- [PR #16](https://github.com/rkdduswns/AICapstone/pull/16)의 기존 ZIP은 `b12a82a` 빌드다.
  설정 영속화를 포함하지 않으며 이 EXE에서는 Backend 재실행 시 설정이 초기화된다.
- 현재 통합 소스는 같은 DB에 저장한 일시정지·차단 프로그램·클립보드 사용 설정을 복원한다.
  새 이름 빌드·실행은 검증했으며 결과는 [통합 검증](../reports/gangsearch-integration.md)을 따른다. 과거 ZIP의 검증 결과로 대신하지 않는다.
  소스 검증 근거는 [설정 영속화 보고서](../reports/privacy-settings-persistence.md)를 따른다.

## 실행

1. `강써치-Windows-x64.zip`을 다운로드하고 압축을 푼다.
2. 답변 생성 기능도 사용할 경우 PowerShell에서 `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_ollama_windows.ps1`을 실행한다. 이미 Ollama와 모델이 준비되어 있으면 확인만 하고 건너뛴다.
3. 이 브랜치에서 빌드한 ZIP은 두 EXE를 같은 폴더에 둔 채 `강써치-Client.exe`만 실행한다. 서버가 없으면 콘솔 없이 시작하고, 호환되는 서버가 이미 있으면 연결한다.
4. X는 트레이로 숨긴다. 알림 또는 트레이 아이콘을 누르거나 다시 실행하면 원래 창이 열린다. 끝낼 때는 트레이의 **강써치 종료**를 누른다. 직접 실행한 Backend는 해당 콘솔에서 Ctrl+C로 종료한다.

이전 `183c974` ZIP은 Backend → Client 순서로 직접 실행해야 한다.

첫 실행에는 포함된 런타임을 임시 폴더에 풀기 때문에 시간이 걸릴 수 있다.
Backend는 현재 작업을 수집하고 `127.0.0.1:8765`에서만 응답한다. DB는 사용자 홈의
`.contexttrace/activity.db`에 저장하며 EXE 옆이나 임시 압축 해제 폴더에 저장하지 않는다.
기존 데이터를 이어 읽기 위해 구형 DB 폴더명은 유지한다. 신규 DB의 클립보드 초기 설정은 꺼짐이다. 설정 재시작 동작은 위의 빌드 범위를 따른다.
개발용 빌드에는 코드 서명이 없다.

브라우저를 처음 연결할 때 **현재 작업·연결 → 브라우저 확장 연결**을 연다.

1. Chrome 또는 Edge의 확장 관리 화면에서 개발자 모드를 켜고 `browser-extension` 폴더를 압축해제 확장으로 로드한다.
2. 확장에서 **연결 키 파일 선택**을 누르고 앱에 표시된 키 파일 경로를 지정한다. 기본 실행 시 서버가 `%USERPROFILE%\.contexttrace\browser-token`을 생성하고 다음 실행에도 같은 키를 사용한다. 별도 DB 경로로 실행하면 그 DB 폴더에 키를 만든다.
3. 포트를 확인하고 **연결 설정 저장 → 모든 사이트 URL 자동 연결 켜기**를 누른다. 이후 활성 탭에 2초 이상 머물면 주소가 작업의 첫 자료가 된다. 본문이 필요한 사이트에서는 **이 사이트 본문 자동 저장 켜기**도 선택한다.

서버에 별도 키를 지정한 경우 확장에 그 값을 직접 입력한다. 서버는 `GANGSEARCH_BROWSER_TOKEN`, `CONTEXTTRACE_BROWSER_TOKEN`, 키 파일 순으로 사용한다. 우선하는 환경 변수가 빈 값이면 브라우저 수집이 꺼진다.

최근 기록에서 작업을 선택한 뒤 문서를 연결할 수 있다. 상세 순서는 함께 제공한 `HISTORY-LINKING.md`를 따른다.
해당 문서의 소스 실행 명령은 EXE 실행으로 바꾸고, 확장 폴더는 `browser-extension`을 사용한다.
URL 차단은 개인정보 설정과 기록의 우클릭 메뉴에서 설정한다. 프로젝트·문서는 해당 작업과 전체 경로를 확인할 수 있을 때 자동 연결한다.

## 포트와 데이터 경로 변경

기본 포트를 다른 프로그램이 사용 중이면 두 프로그램에 같은 포트를 지정한다.
Backend가 이미 켜져 있다면 하나만 실행한다.
설정 영속화 소스를 재빌드한 버전에서는 `--db-path`로 지정한 DB의 설정도 함께 사용한다.
같은 DB를 사용하는 별도 Backend 프로세스 사이의 정책 실시간 동기화는 지원하지 않는다.

```powershell
.\강써치-Backend.exe --port 8766 --db-path "C:\검증 자료\activity.db"
.\강써치-Client.exe --port 8766
```

## 소스에서 다시 빌드

저장소 루트의 Windows x64 Python 3.12 환경에서 실행한다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[dev,build]"
.\.venv\Scripts\python.exe tools/build_windows.py
.\.venv\Scripts\python.exe tools/smoke_windows_exe.py
```

산출물은 `dist/강써치-Windows-x64.zip`이며 내부에 실행 파일 두 개, 확장,
실행 안내, `BUILD.json`(소스 커밋·도구 버전), `SHA256SUMS.txt`가 있다.
GitHub PR의 `Windows EXE package` workflow도 같은 명령으로 빌드·검증한 ZIP을 30일간 보관한다.
빌드 의존성은 일반 실행 의존성과 분리했다. 생성 EXE·DB·토큰은 Git에 넣지 않는다.

PyInstaller onefile과 Windows windowed/console 설정을 사용하며 Backend에는 Uvicorn 동적 모듈과
프로젝트 버전 메타데이터를 포함한다. Linux에서 Windows EXE를 만든 것으로 간주하지 않는다.
근거: [패키징 동작](https://pyinstaller.org/en/stable/operating-mode.html),
[CLI 옵션](https://pyinstaller.org/en/stable/usage.html).

자동 검증은 소스 import 경로 없이 한글/공백 경로에서 EXE를 실행하고 실제 HTTP·PDF/DOCX 추출·SQLite·
일시정지 거부·네이티브 Qt 창의 연결 진단을 확인한다. Windows 10/11의 사용자 배율·실제 창 전환 수동 검증은 별도다.

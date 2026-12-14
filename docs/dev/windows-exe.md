# 강써치 Windows 실행 파일

Windows 설치 파일과 휴대용 ZIP에는 CPU 추론 런타임과 E5 모델이 포함된다. AI 질문을 선택하면 Client가 Ollama와 답변 모델을 확인한다. Ollama 설치와 누락된 모델 다운로드에는 인터넷 연결이 필요하다.

대상: Windows 10/11 x64. Client와 Backend는 서로 독립된 단일 EXE다.
표시명은 강써치이며 Python 배포 식별자는 `gangsearch`다. Python·pip 설치 없이 실행한다. 실행 안내와 현재 소스의 기능 범위는 빌드 커밋으로 구분한다.

- [PR #16](https://github.com/rkdduswns/AICapstone/pull/16)의 기존 ZIP은 `b12a82a` 빌드다.
  설정 영속화를 포함하지 않으며 이 EXE에서는 Backend 재실행 시 설정이 초기화된다.
- 현재 통합 소스는 같은 DB에 저장한 일시정지·차단 프로그램·클립보드 사용 설정을 복원한다.
  새 이름 빌드·실행은 검증했으며 결과는 [통합 검증](../reports/gangsearch-integration.md)을 따른다. 과거 ZIP의 검증 결과로 대신하지 않는다.
  소스 검증 근거는 [설정 영속화 보고서](../reports/privacy-settings-persistence.md)를 따른다.

## 설치 파일로 시작하기

1. Windows 10/11 x64에서 `강써치-설치.exe`를 실행한다. 현재 사용자 계정에 설치되며 마지막 화면에서 **강써치 초기 설정 시작**을 선택하면 통합 설정이 열린다. 나중에는 강써치 메뉴의 **통합 설정**이나 Windows 시작 메뉴의 **강써치 초기 설정**에서 다시 열 수 있다.
2. 작업 기록·복사 텍스트·AI 질문·웹 URL과 본문을 함께 사용하려면 **모두 선택**을 누른다. 직접 고를 때는 **브라우저 수집 범위**에서 URL만 연결하거나 화면에 보이는 본문까지 저장하도록 선택할 수 있다. Chrome 또는 Edge를 고른다. 프로필이 여러 개면 최근에 사용한 프로필이 먼저 표시된다. 강써치를 사용할 프로필을 확인하고 **선택한 설정 적용**을 누른다.
3. 연결 탭을 열어 둔 채 강써치의 **확장 관리**를 누른다. 선택한 프로필에서 강써치 확장 0.4.4 이상이 켜져 있으면 새 탭에 관리 화면이 열린다. 안내가 표시되면 **확장 관리 주소 복사**를 누르고 그 탭에서 `Ctrl+L` → `Ctrl+V` → `Enter`로 이동한다. Chrome은 `chrome://extensions/`, Edge는 `edge://extensions/`다.
   - 처음 설치할 때는 개발자 모드를 켠다. **확장 폴더 경로 복사**로 경로를 복사한 뒤 브라우저의 **압축해제된 확장 프로그램 로드**에서 그 폴더를 선택한다. 기본 설치 폴더는 `%LOCALAPPDATA%\Programs\GangSearch\browser-extension`이다.
   - 기존 설치를 갱신할 때는 **강써치 페이지 연결**을 켜고 새로고침한다. 프로필 목록을 읽을 수 없으면 브라우저에서 연결 탭과 같은 프로필을 선택한다.
4. 같은 브라우저의 **강써치 브라우저 연결** 탭으로 돌아가 **선택한 설정 적용**을 누르고 요청한 권한을 승인한다. 확장과 로컬 서버가 자동으로 연결된다. 마법사에 **설정을 적용했습니다**가 표시되면 **강써치 시작**을 누른다.

설치 마법사가 새로 만드는 작업 DB는 사용자가 기록을 선택할 때까지 일시정지 상태다. 기존 DB의 기록·차단 목록과 이전 설정은 이어서 사용한다. 이후 실행은 저장한 설정과 해당 브라우저 프로필의 권한을 사용한다. 전체 사이트를 허용했더라도 해당 사이트의 확장 팝업에서 **이 사이트 자동 연결 끄기** 또는 **이 사이트 본문 자동 저장 끄기**를 선택할 수 있다.

## 휴대용 ZIP 실행

1. `강써치-Windows-x64.zip`을 다운로드하고 압축을 푼다.
2. 압축을 푼 폴더에서 `강써치-Client.exe`를 실행한다. 두 EXE와 `models`, `browser-extension` 폴더, `setup_ollama_windows.ps1`을 함께 둔다. 같은 통합 설정을 열려면 이 폴더에서 `.\강써치-Client.exe --setup`을 실행한다. AI 준비가 켜져 있으면 Client가 Ollama 설치·서버 시작·지정된 답변 모델(기본 `qwen2.5:3b`) 다운로드 중 필요한 단계를 실행한다.
3. 준비 중에도 작업을 기록하고 검색할 수 있다. **현재 작업·연결**에서 모델 상태를 확인한다. 설치나 다운로드에 실패하면 인터넷 연결과 디스크 공간을 확인하고 **AI 준비 재시도**를 누른다. PowerShell에서 직접 준비하려면 `powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_ollama_windows.ps1`을 실행한다.
4. X는 트레이로 숨긴다. 알림 또는 트레이 아이콘을 누르거나 다시 실행하면 원래 창이 열린다. 끝낼 때는 트레이의 **강써치 종료**를 누른다. 직접 실행한 Backend는 해당 콘솔에서 Ctrl+C로 종료한다.

이전 `183c974` ZIP은 Backend → Client 순서로 직접 실행해야 한다.

첫 실행에는 포함된 런타임을 임시 폴더에 풀기 때문에 시간이 걸릴 수 있다.
Backend는 현재 작업을 수집하고 `127.0.0.1:8765`에서만 응답한다. DB는 사용자 홈의
`.contexttrace/activity.db`에 저장하며 EXE 옆이나 임시 압축 해제 폴더에 저장하지 않는다.
기존 데이터를 이어 읽기 위해 구형 DB 폴더명은 유지한다. 신규 DB의 클립보드 초기 설정은 꺼짐이다. 설정 재시작 동작은 위의 빌드 범위를 따른다.
개발용 빌드에는 코드 서명이 없다.

브라우저를 수동으로 연결하는 기존 방식도 지원한다. **현재 작업·연결 → 브라우저 확장 연결**에서 확장 폴더와 키 파일 위치를 확인한다. 확장 설정에서 포트 확인 후 **연결 키 파일 선택**으로 키를 지정한다. 직접 운영하는 서버가 별도 키를 사용하면 해당 키를 입력한다. 서버는 `GANGSEARCH_BROWSER_TOKEN`, `CONTEXTTRACE_BROWSER_TOKEN`, 키 파일 순으로 사용한다. 우선하는 환경 변수가 빈 값이면 브라우저 수집이 꺼진다.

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

ZIP 산출물은 `dist/강써치-Windows-x64.zip`이며 내부에 실행 파일 두 개, 확장,
실행 안내, `BUILD.json`(소스 커밋·도구 버전), `SHA256SUMS.txt`가 있다. Inno Setup 6을 설치한 뒤 `.\.venv\Scripts\python.exe tools/build_windows_installer.py`를 실행하면 같은 배포 폴더로 `dist/강써치-설치.exe`를 만든다.
GitHub PR의 `Windows EXE package` workflow는 검증한 ZIP과 설치 파일을 개별 아티팩트로 30일간 보관한다.
빌드 의존성은 일반 실행 의존성과 분리했다. 생성 EXE·DB·토큰은 Git에 넣지 않는다.

PyInstaller onefile과 Windows windowed/console 설정을 사용하며 Backend에는 Uvicorn 동적 모듈과
프로젝트 버전 메타데이터를 포함한다. Linux에서 Windows EXE를 만든 것으로 간주하지 않는다.
근거: [패키징 동작](https://pyinstaller.org/en/stable/operating-mode.html),
[CLI 옵션](https://pyinstaller.org/en/stable/usage.html).

자동 검증은 소스 import 경로 없이 한글/공백 경로에서 EXE를 실행하고 실제 HTTP·PDF/DOCX 추출·SQLite·
일시정지 거부·네이티브 Qt 창의 연결 진단을 확인한다. Windows 10/11의 사용자 배율·실제 창 전환 수동 검증은 별도다.

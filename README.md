# 강써치

> Windows 작업 로그 기반 개인 지식 출처 역추적 RAG 시스템

강써치는 Windows 환경에서 사용자의 작업 맥락을 자동으로 기록하고, 자연어 검색을 통해 과거에 확인한 정보의 실제 출처와 작업 맥락을 다시 찾는 프로젝트입니다.

Windows에서 처음 사용할 때는 `강써치-설치.exe`를 실행하세요. 통합 설정에서 작업 기록, 클립보드, 브라우저 URL·본문, Ollama를 함께 선택할 수 있습니다. [Windows 설치 안내](docs/dev/windows-exe.md)

기존 사용자는 앱과 함께 Chrome·Edge의 **강써치 페이지 연결** 확장도 **0.4.4**로 갱신하세요. 프로필이 여러 개면 통합 설정에서 사용할 프로필을 고르세요. **확장 관리**를 눌러 안내가 열리면 표시된 주소를 해당 탭의 주소창에 붙여 넣고 확장을 새로고침하세요. URL 차단 규칙이 하나라도 있으면 확장이 주소를 확인한 탭만 기록합니다. 이때 Windows가 복사한 탭을 구분할 수 없어 두 브라우저의 복사문 수집은 모두 중단합니다. [변경 사항과 사용 방법](docs/dev/desktop-background.md)

## 프로젝트 문서

- [기획 및 추상설계](etc/기획-및-추상설계.md)
- [개발 지침](etc/개발-지침.md)
- [개발 Phase](etc/phases/README.md)
- [Client 개발 브랜치 통합 기준](docs/dev/branch-integration.md)
- [Phase 11–14 API 통합·모델 실행](docs/dev/phase11-14-api-integration.md)
- [Phase 11–14 검증 결과](docs/reports/phase11-14-api-integration.md)
- [Backend 통합 설계](docs/dev/backend-integration-plan.md)
- [이름 변경·통합 검증](docs/reports/gangsearch-integration.md)
- [현재 코드·문서 정합 검토](docs/reports/documentation-reconciliation.md)
- [Phase 전체 체크리스트·작업 이력](etc/phases/00-progress.md)
- [Phase 1 완료 조건](etc/phases/phase001.md)
- [개발 환경 설치](docs/dev/development-setup.md)
- [Windows EXE 실행·빌드](docs/dev/windows-exe.md)
- [Phase 1 상태 통신 규격](docs/dev/health-api.md)
- [Phase 2 현재 창 통신 규격](docs/dev/current-activity-api.md)
- [Phase 2 Client 구현 및 검증](docs/reports/phase2-client.md)
- [Phase 3 시간 표시 규격](docs/dev/activity-timing-api.md)
- [Phase 3 Client 구현 및 검증](docs/reports/phase3-client.md)
- [Phase 4 최근 기록 규격](docs/dev/recent-records-api.md)
- [Phase 4 Client 구현 및 검증](docs/reports/phase4-client.md)
- [Phase 5 개인정보 설정 규격](docs/dev/privacy-api.md)
- [Phase 5 Client 구현 및 검증](docs/reports/phase5-client.md)
- [Phase 6 클립보드 규격](docs/dev/clipboard-api.md)
- [Phase 6 Client 구현 및 검증](docs/reports/phase6-client.md)
- [Phase 7 브라우저 출처·URL 설정 규격](docs/dev/browser-api.md)
- [Phase 7 Client 구현 및 검증](docs/reports/phase7-client.md)
- [Phase 8 저장 웹 본문 규격](docs/dev/web-content-api.md)
- [Phase 8 Client 구현 및 검증](docs/reports/phase8-client.md)
- [Phase 9 문서 출처·저장 본문 규격](docs/dev/document-content-api.md)
- [Phase 9 Client 구현 및 검증](docs/reports/phase9-client.md)
- [Phase 10 검색 데이터 계약](docs/dev/search-data-contract.md)
- [Phase 10 Shared 구현 및 검증](docs/reports/phase10-shared.md)
- [Phase 11 조건 검색 API](docs/dev/search-api.md)
- [Phase 11 Client 구현 및 검증](docs/reports/phase11-client.md)
- [현재 기술 스택](docs/dev/technology-stack.md)
- [웹·문서 이력 연결 실행 안내](docs/dev/history-source-linking.md)
- [PR #33 서버 개발 인계와 완료 기준](docs/dev/pr33-backend-handoff.md)

Phase 1 실행 골격 및 Client–Backend 연결을 완료했습니다(2026-09-24).
Linux 및 Windows 자동 테스트와 사용자 실행 확인을 근거로 완료 처리했습니다.
Phase 2–9는 Client 현재 창·시간·최근 기록·개인정보/클립보드/URL 설정·복사 텍스트·브라우저 출처·저장 웹/문서 본문·파일 출처 화면과 Shared 구조를 먼저 구현했습니다.
main에 Backend의 Windows 감지·세션 저장·브라우저 수신·문서 추출 구현이 반영됐습니다.
통합 작업 브랜치에서는 현재 창·기록·개인정보/클립보드 설정·문서 가져오기와 웹·문서의 작업 ID 연결을 실제 API에 연결했습니다.
이전 통합 ZIP은 수동 연결을 사용합니다. 후속 데스크톱 브랜치는 [사이트별 자동 연결과 문서 경로 대조](docs/dev/desktop-background.md)를 추가합니다.
2026-11-27 통합 브랜치 `feat/phase11-14-api-integration`에서는 최신 `feat/phase11-backend 4ba10cf`와 main `7e0991e`를 합류해 실제 조건/의미 검색·RAG·세션/삭제 API까지 연결했습니다. 후속 데스크톱 브랜치에서는 허용 사이트의 탭과 확인 가능한 로컬 원본을 자동 연결하며, 개별 작업을 표시합니다. Windows 실사용과 실제 모델 품질 검증은 남아 있습니다. main에는 아직 병합하지 않았습니다.
최신 진행 상태와 검증 근거는 [개발 Phase](etc/phases/README.md)에 기록합니다.

2026-11-13부터 완료된 Client 작업의 개발 통합 기준은 `client_dev`입니다.
소형 UI와 기존 실제 연결 기반을 함께 보존하며, `main` 반영과 별도 Backend 작업은
[브랜치 통합 기준](docs/dev/branch-integration.md)에 따라 구분합니다.
문서 대조 시작점은 `client_dev 69473fe`와 `main 7c30798`입니다. 후속 통합본은 최근 기록 정렬(PR #17), 보호 설정 영속화(PR #18), 읽기 전용 검색 전처리·청크(PR #19·#20)를 포함합니다. 최종 반영·검증은 [통합 검증](docs/reports/gangsearch-integration.md)을 따릅니다.
Phase 12·13의 일반 실행은 실제 HTTP를 사용합니다. 의미 검색에는 E5, 답변 생성에는 E5와 로컬 Ollama를 사용합니다. Windows 소스 환경은 `tools/setup_windows.ps1`로 준비할 수 있습니다. [API 통합 안내](docs/dev/phase11-14-api-integration.md)

설치 후 `python -m backend`로 Backend를 실행하고 `http://127.0.0.1:8765/health`에서 확인합니다.
검증 명령: `python -m pytest -q`, `python -m ruff check src tests`.
[1A 구현 및 검증 결과](docs/reports/phase1-backend.md)를 참고하세요.

## 실제 Client–Backend 실행

Python 설치 없이 실행할 Windows x64 배포판은 Client·Backend 각각의 단일 EXE로 빌드합니다.
현재 Windows ZIP은 폴더 전체를 압축 해제하고 `강써치-Client.exe`를 실행합니다. ZIP에 E5가 포함돼 있고, Client가 백그라운드에서 Ollama 설치와 서버 시작, 답변 모델 준비를 자동으로 처리합니다. 기본 모델은 `qwen2.5:3b`이며 이미 준비된 모델은 바로 사용합니다. 준비 상태는 **현재 작업·연결**에서 확인합니다. [백그라운드 실행과 자동 출처 연결](docs/dev/desktop-background.md)
[실행·재빌드 안내](docs/dev/windows-exe.md)를 참고하세요.

의존성을 설치한 뒤 프로젝트 루트의 PowerShell 두 개에서 각각 실행합니다.

```powershell
# 첫 번째 터미널: 진행 중 세션도 같은 작업 ID로 저장·갱신합니다.
.\.venv\Scripts\python.exe -m backend
```

```powershell
# 두 번째 터미널: 연결 확인 후 현재 작업·최근 기록·설정·원본 경로 변경을 사용합니다.
.\.venv\Scripts\python.exe -m client
```

최근 기록과 전체 작업 기록의 `출처 연결 옵션 → 원본 파일 찾기·변경`에서 빈 경로를 지정하거나 기존 원본을 교체합니다. PDF·DOCX는 본문을 다시 읽어 답변 근거를 갱신합니다.
문서 저장 시각과 원래 작업 시각은 별도로 보존합니다. 대상 없이 문서만 가져올 수도 있습니다.
Chrome/Edge 확장 설치와 토큰 설정은 [이력 연결 안내](docs/dev/history-source-linking.md)를 따릅니다.
현재 소스는 일시정지·차단 프로그램·클립보드 설정을 같은 DB에서 복원합니다. 신규 DB의 클립보드 수집은 기본 꺼짐입니다. PR #16의 과거 ZIP은 설정 영속화가 없는 구버전입니다.
[통합 범위·검증·남은 기능](docs/reports/client-backend-integration.md)을 확인하세요.
가상 검색 화면 검증과 이전 Phase 도구의 위치는 [개발 환경 안내](docs/dev/development-setup.md#검색-화면-미리보기)를 따릅니다.

## 디렉토리 구조

```text
AICapstone/
├─ src/
│  ├─ client/
│  ├─ backend/
│  ├─ browser/
│  │  ├─ extension/      # Windows ZIP에 넣는 페이지 연결 확장
│  │  └─ contexttrace/   # 별도 자동 수집 확장과 Native Messaging 호스트
│  └─ shared/
├─ tests/
│  ├─ browser/
│  ├─ client/
│  ├─ backend/
│  └─ integration/
├─ tools/
├─ docs/
│  ├─ dev/
│  └─ reports/
├─ etc/
│  ├─ 기획-및-추상설계.md
│  ├─ 개발-지침.md
│  └─ phases/
├─ .github/
│  └─ workflows/
├─ .gitignore
├─ README.md
└─ pyproject.toml
```

- `src/`: 실제 프로그램 소스
- `tests/`: 단위 및 통합 테스트
- `tools/`: 빌드·검증·미리보기와 소스 설치 보조 스크립트
- `docs/`: 구현 관련 기술 문서 및 결과 보고
- `etc/`: 프로젝트 기획, 개발 규칙, Phase 관리 문서
- `.github/`: GitHub 자동화

Windows ZIP의 확장은 [페이지 연결 안내](docs/dev/history-source-linking.md)를 따른다.
기존 루트 `browser/`에서 설치했다면 [ContextTrace 경로 변경 및 재등록](docs/dev/contexttrace-browser.md)을 확인한다.

`client`와 `backend` 내부 구조는 실제 구현이 진행되면서 필요한 기능 단위로 추가합니다.

Client는 `python -m client`로 실행하면 440×112 논리 픽셀의 작은 검색창으로 시작합니다.
`--port 8765`처럼 Backend 포트를 지정할 수 있습니다.
세 줄 모양의 메뉴 아이콘에서 작업 기록·검색·현재 작업·개인정보 설정을 엽니다. 탭 제목을 끌어 순서를 바꾸면 다음 실행에도 적용됩니다. 메뉴는 관리 탭 순서를 따릅니다.
작은 검색창의 연결 상태를 누르면 마지막 서버 응답과 확인 시각이 별도로 열립니다. 같은 버튼을 다시 누르거나 바깥을 클릭하거나 Esc를 누르면 닫힙니다. 서버에 다시 연결하려면 팝업에서 **연결 확인**을 누르세요.
`검색으로 돌아가기` 또는 Esc를 누르면 검색 입력과 결과·정렬 상태를 유지한 검색창으로 돌아갑니다.
소형 창의 **기록 검색**은 입력한 제목을 관리 검색으로 넘깁니다. **AI 질문** 또는 Enter는 `/records/answer`에 요청해 실제 저장 근거와 답변을 표시합니다. 모델 미설치/중지·근거 부족·오류를 구분합니다. 조건 검색은 `/records/search`, 의미 검색은 `/records/semantic-search`로 연결합니다. 가상 답변·근거 화면은 `python tools/preview_compact_search.py`로 확인할 수 있습니다.
요약의 `자세히 보기`로 전체 답변을 엽니다. 상세에서는 근거 수·선택 목록·세 점 메뉴 아이콘을 한 줄로 표시합니다. 단독 인용은 해당 문장을 강조합니다. 여러 근거가 한곳에 붙으면 선택한 번호만 강조합니다. 원문과 읽던 위치는 유지합니다. 답변의 세 점 메뉴에서 `답변 복사`, `답변 처음으로`, `선택한 근거의 인용 위치로`를 실행하고, 근거의 세 점 메뉴에서 내용 표시·출처 정보·복사·정렬을 선택합니다. 근거 내용은 기본 숨김 상태이며 근거 부족 응답에서는 내용을 먼저 표시합니다. 첫 검색 전의 결과 열기와 결과 숨기기는 메뉴 아이콘에 두고, 상세의 `요약으로` 또는 Esc로 한 단계 돌아갑니다.
검색·보조·도구 동작의 강조 수준과 글자·여백을 통일하며 운영체제 팔레트와 화면 배율을 따릅니다.
[검색 중심 소형 창의 동작과 남은 연결](etc/compact-search-window.md)을 따릅니다.
[소형 창과 기존 Backend의 통합 범위·최신 Backend 계약 차이](docs/dev/compact-backend-integration.md)를 확인하세요.
[Client 및 Windows 검증 결과](docs/reports/phase1-client-windows.md).

Phase 2는 현재 Windows 창의 프로그램과 제목을 조회합니다.

Phase 3 Client는 작업 시작 시각과 Backend 누적 활성 시간을 표시합니다. 시간 정보가 없는 기존 응답도 지원합니다.

Phase 4 Client는 `최근 기록` 탭에서 최근 20건과 상세 시간을 조회합니다. 최근 기록과 전체 작업 기록은 해당 탭을 열거나 강써치로 돌아오면 갱신됩니다. 같은 전경 작업을 2초 이상 확인한 뒤에만 기록을 남깁니다.

Phase 5 Client는 어느 탭에서나 일시정지·재개를 요청하고, 개인정보 보호 탭에서 차단 프로그램 목록을 적용합니다.
프로그램 차단은 작업 수집에, URL 차단은 확장의 웹 출처·본문 저장과 저장 자료 조회에 적용됩니다.

Phase 6 Client는 개인정보 보호 탭에서 클립보드 기록 사용 여부를 설정하고, 최근 작업 상세의 복사 텍스트를 조회합니다.
같은 문구를 다시 복사해도 별도 항목으로 기록합니다. [Windows에서 직접 확인하는 방법](docs/dev/desktop-background.md#windows에서-클립보드-확인)을 참고하세요.

웹 작업은 수집한 URL을, 파일 작업은 확인한 원본 경로를 해당 작업의 연결 자료 1번에 자동으로 등록합니다. 최근 기록과 전체 작업 기록에서 확인할 수 있습니다.
도메인·전체 URL·URL 시작 부분 규칙을 편집하고 명시적으로 적용합니다.
ZIP 확장은 허용한 사이트의 활성 탭을 실제 작업 ID에 자동 연결합니다. 본문은 별도 허용이 필요합니다. 기록에 연결된 주소는 우클릭 메뉴에서 차단할 수 있습니다.

Phase 8 Client는 최근 기록의 `웹 본문` 탭에서 저장된 텍스트·출처·수집 시각을 확인합니다.
통합 브랜치의 실제 웹 본문 조회 API가 연결됐습니다. 같은 페이지의 본문을 다시 보내면 저장 내용을 갱신하고, 차단한 URL은 수집과 조회에서 제외합니다.

Phase 9 Client는 파일 경로·유형과 저장 문서 본문·추출 시각을 확인합니다.
통합 브랜치는 실제 PDF/DOCX 추출·저장과 명시적 작업/파일 경로 연결을 지원합니다. Windows에서 확인 가능한 원본은 자동 연결하며, 과거 작업의 원본은 **출처 연결 옵션 → 파일 선택**에서 지정합니다.

Phase 10은 검색 문서 조각과 확보 당시 출처의 Shared 계약 및 Client 수신 검증을 제공합니다.
원본 작업 ID·URL/파일 경로·열람/본문 확보 시각을 유지합니다.
현재 통합 브랜치에는 Backend 전처리·색인·저장/삭제와 검색 API가 포함됩니다. 기본 수집은 모델 없이 저장하며 의미 검색 시 실제 모델로 벡터를 생성합니다.

Phase 11 Client는 관리 화면의 검색 탭에서 제목·프로세스명·출처·날짜 조건을 제출하고 결과 목록/상세를 확인합니다.
현재 통합 브랜치는 실제 저장소 필터·정렬·보호 정책과 Client 연동을 자동 검증했습니다.

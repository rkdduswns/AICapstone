# ContextTrace Chrome 커넥터 (소스 설치용)

| 구현 | 수집 시점과 인증 | 배포 |
|---|---|---|
| [강써치 페이지 연결](../../src/browser/extension) | 데스크톱 마법사와 브라우저의 최종 승인으로 자동 연결한다. URL만 또는 화면에 보이는 본문까지 선택하고, 팝업에서 사이트별 예외를 설정한다. | `강써치-설치.exe`와 휴대용 ZIP의 `browser-extension`. [설치 및 사용](windows-exe.md) |
| [ContextTrace](../../src/browser/contexttrace) | 페이지를 불러오면 활성 Chrome 작업에 주소·제목과 화면에 보이는 본문을 연결한다. Chrome이 로컬 Native Messaging 호스트에 토큰을 요청한다. | 소스 전용. Windows ZIP에 포함하지 않는다. |

소스 전용 확장은 본문을 읽기 전과 주소를 보내기 직전에 활성 탭과 작업 ID를 확인한다. 주소를 저장할 때 `record_id`를 함께 보내고, 응답의 `activity_record_id`가 현재 작업과 일치할 때만 해당 출처에 본문을 보낸다. 작업 ID를 확인할 수 없거나 탭이 바뀌면 수집을 중단한다.

두 확장의 권한과 수집 시점이 다르므로 같은 확장의 두 설치 단계로 취급하지 않는다.
확장과 네이티브 호스트는 실행 중에도 필요한 프로그램이므로 `src/browser/`에 두고,
Windows에서 한 번 실행하는 등록 스크립트는 `tools/`에 둔다.

## 기존 루트 browser/ 설치를 옮기는 경우

1. 기존 ContextTrace 확장을 비활성화한다. Chrome의 확장 관리 화면에서 개발자 모드를 켜고
   새 폴더 `src/browser/contexttrace/extension`을 **압축해제된 확장 프로그램 로드**로 선택한다.
2. 새로 표시된 확장 ID를 복사한다. 경로가 달라졌으므로 예전 ID를 그대로 가정하지 않는다.
3. Windows PowerShell에서 저장소 루트를 기준으로 아래 명령을 실행한다.
   호스트를 실행하려면 Windows에서 Python 3을 사용할 수 있어야 한다.

   ```powershell
   .\tools\setup_chrome.ps1 -ExtensionId '여기에_새_확장_ID'
   ```

4. 등록 스크립트는 새 호스트 폴더에 매니페스트를 생성하고 현재 사용자 Chrome 레지스트리 항목을
   갱신한다. Chrome을 다시 시작한다. 이전 확장은 제거해도 된다.

Windows 배포 확장은 통합 설정에서 설치 폴더를 등록하고 브라우저 권한을 승인한다. [배포 확장 연결 절차](history-source-linking.md)

## 인증 상태와 확인 범위

ContextTrace 호스트는 현재 사용자의 `%USERPROFILE%\.contexttrace\browser-token` 파일을 읽는다.
Backend는 시작할 때 `GANGSEARCH_BROWSER_TOKEN`, 이전 이름 `CONTEXTTRACE_BROWSER_TOKEN`, 로컬 키 파일 순으로 연결 키를 선택한다. 환경 변수가 지정되지 않았으면 기본 키 파일을 읽거나 새로 만든다. 소스 전용 호스트에서 사용하려면 Backend가 선택한 키와 호스트의 파일 내용이 일치해야 한다. [키 로딩 코드](../../src/backend/browser_auth.py)

등록을 해제하려면 ContextTrace 확장을 제거한 뒤 PowerShell에서 다음을 실행한다.

```powershell
Remove-Item 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.contexttrace.auth' -Recurse -Force
```

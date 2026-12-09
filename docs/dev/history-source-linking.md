# 작업 이력과 웹·문서 출처 연결

`feat/client-backend-integration`의 수동 연결을 기준으로 한다. `fix/capture-truncation-privacy`에서 본문 잘림 전송과 저장 거부 안내를 보완했다.
2026-11-13 `feat/compact-backend-integration`은 이 연결을 작은 검색창의 일반 실행과 통합한다.
[소형 Client–Backend 통합 범위와 최신 별도 Backend 계약 차이](compact-backend-integration.md)를 함께 확인한다.
[실행 환경](development-setup.md), [검증 결과](../reports/client-backend-integration.md)를 함께 따른다.

## 문서 연결

Windows는 허용된 활성 창에서 확인한 로컬 파일 경로를 해당 작업의 첫 자료로 저장한다. Premiere Pro는 창 제목의 프로젝트 전체 경로를 읽고 파일명 뒤 미저장 표시(`*`)를 제거한다. Word·Excel·PowerPoint·한글은 실행 중인 문서 창의 핸들을 대조해 저장 경로를 확인한다. 과거 기록에 전체 경로가 남아 있고 그 파일을 확인할 수 있으면 빈 연결을 복원한다. 파일명만 있는 과거 기록에는 경로를 추정해 넣지 않는다.

PDF·DOCX 창에 들어가거나 다른 창으로 전환하면 확인된 원본 파일을 다시 읽는다. 저장된 본문이 달라지면 해당 작업의 이전 문서 근거를 교체하고, 다음 의미 검색·답변에서 새 본문을 색인한다. 아직 파일에 저장하지 않은 편집 내용은 읽을 수 없다. 최초 추출 때 읽기 실패·20 MiB 초과·민감 본문이면 경로만 저장한다. 이전에 읽었던 파일의 자동 재추출이 실패하면 기존 본문이 남을 수 있다. 다른 형식은 경로만 연결한다. 최근 기록 또는 전체 작업 기록에서 작업을 선택하고 **출처 연결 옵션 → 파일 선택**으로 파일을 지정한다. PDF·DOCX는 같은 파일을 다시 골라도 본문을 새로 읽는다. 추출·보호 검사가 성공하면 원본 경로와 본문을 함께 교체하고, 다음 의미 검색·답변은 새 본문을 색인한다. 실패하면 기존 연결을 유지한다. 빈 경로로 저장된 작업을 다시 선택하면 당시 창 제목에서 확인할 수 있는 로컬 전체 경로를 재확인한다.

## Chrome·Edge 페이지 연결

아래는 Windows ZIP의 `browser-extension`(소스: `src/browser/extension`) 안내다. [ContextTrace Native Messaging 확장](contexttrace-browser.md)은 별도 구현이다.

확장 팝업에서 모든 사이트의 URL 자동 연결을 한 번 허용하거나 원하는 사이트만 개별 허용하면 활성 페이지의 제목과 주소를 연결한다. 본문은 별도로 허용한 사이트에서만 자동 저장한다.
Windows에서 실제 활성 Chrome/Edge 작업을 감지할 수 있어야 한다.

Backend는 실행 시 브라우저 연결 키 파일을 준비한다. 데스크톱의 **현재 작업·연결 → 브라우저 확장 연결**에서 확장 폴더와 기본 키 파일 경로를 확인할 수 있다.

1. Chrome은 `chrome://extensions`, Edge는 `edge://extensions`를 연다.
2. 개발자 모드를 켜고 `압축해제된 확장 프로그램 로드`에서 저장소의 `src/browser/extension` 폴더를 선택한다.
3. 처음 설치하거나 미연결 상태에서 업데이트하면 확장 설정 탭이 열린다. 직접 열 때는 확장 아이콘에서 `연결 키 파일 선택`을 누른다.
4. 포트(기본 8765)를 확인하고 키 파일을 선택한다. 확장이 로컬 Backend에 키를 확인하고 설정을 저장한다. 별도 토큰을 쓰는 경우 입력 후 `연결 확인 및 저장`을 누른다.
5. 저장할 웹페이지에서 확장 아이콘을 눌러 `이 사이트 URL·본문 자동 연결 켜기`를 허용한다. 주소만 전체 사이트에서 저장하려면 `모든 사이트 URL 자동 연결 켜기`를 선택한다. 주소 연결이 이미 켜진 사이트에서는 `이 사이트 본문 자동 저장 켜기`로 본문을 추가한다.
6. 해당 탭을 2초 이상 본 뒤 **전체 작업 기록 → 연결 자료 → 저장 본문 보기**에서 선택한 페이지의 본문을 확인한다.

`POST /browser/connection`은 수집에 쓰는 Bearer 키를 확인한다. 이 요청은 주소나 본문을 저장하지 않는다. 키는 확장의 로컬 저장소에 보관하며 서버 키를 변경한 경우 다시 연결한다.
확장 팝업에서 마지막 자동 연결 결과를 확인할 수 있다. 결과 안내에는 방문 주소·제목·본문을 넣지 않는다. 내부 페이지·새 탭·로컬 파일에서는 연결하지 않는다. Backend 중지·일시정지·프로그램 차단·민감 패턴·토큰 오류는 실패로 표시한다.
본문을 읽는 사이 페이지/작업이 바뀌면 재시도해야 한다. 출처 저장 이후 본문 저장만 실패한 경우에는 부분 성공임을 표시한다.
URL은 기존 Backend 보호 규칙대로 query·fragment를 제거한 값을 저장한다.

기본 권한은 `activeTab`, `scripting`, `storage`, `http://127.0.0.1/*`이다. 모든 사이트 URL 자동 연결은 선택 권한 `tabs`를 사용하고, 사이트 본문 접근 권한은 별도로 요청한다.
페이지 본문은 읽을 수 있는 표시 텍스트를 사용한다. 입력 폼·편집기·숨긴 영역은 건너뛴다.
최대 100,000 UTF-16 단위까지 전송하며 경계에 걸린 문자는 통째로 제외한다.
본문을 잘랐으면 `truncated: true`, 전체를 보냈으면 `false`를 본문 요청에 담는다.
본문 저장이 성공한 뒤 팝업에서 일부만 저장됐는지 알 수 있다.
URL 차단 규칙은 서버가 출처와 본문을 저장하기 전에 확인한다.
[activeTab 권한](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)과
[확장의 교차 출처 요청](https://developer.chrome.com/docs/extensions/develop/concepts/network-requests)을 기준으로 구성했다.

## 저장·조회 계약

| 경로 | 연결 계약 |
|---|---|
| `GET /activity/current` | 같은 전경 작업을 2초 이상 확인한 뒤 `data.record_id`에 실제 작업 ID를 반환한다. 그전에는 ID가 null이다. |
| `POST /browser/source` | Bearer 토큰과 선택적 `record_id`를 받는다. ID가 있으면 현재 브라우저 프로세스·작업을 대조한다. 응답 `activity_record_id`가 최종 연결 ID다. |
| `POST /browser/content` | 확장은 출처 ID·본문·`truncated`를 보낸다. PR #16의 Backend는 출처 ID와 본문을 사용한다. 연결된 출처는 같은 작업이 계속 활성 상태이고 최신 출처일 때만 저장한다. 재전송은 같은 본문 행을 갱신한다. |
| `POST /documents` | multipart `file`, 선택적 `record_id`, `file_path`. 연결 요청은 desktop 헤더·Origin 부재·존재하는 작업·Windows 절대 경로·파일 이름 일치를 검사한다. |
| `GET /records/recent` | 최신 `browser`·`document`와 작업의 첫 번째 연결 자료 `primary_material`을 반환한다. |
| `GET /records/timeline` · `GET /records/{id}/materials` | 목록과 상세에서 같은 `primary_material`을 반환한다. 형태는 `{"kind":"web","value":"https://example.test/notes"}` 또는 `{"kind":"file","value":"C:\\자료\\보고서.pdf"}`이며, 확인된 자료가 없으면 null이다. |
| `GET /records/web-content?record_id=…` | 기본값은 작업의 최신 웹 출처다. `source_id`를 함께 보내면 해당 작업에 연결된 지정 출처의 본문을 읽는다. 본문 미수집 자료는 `content: null`이다. |
| `GET /records/document-content?record_id=…` | 작업에 연결된 파일 경로와 저장 문서 본문을 반환한다. |

문서 연결 헤더는 `X-ContextTrace-Client: desktop`이다. 본문 조회는 기존 Shared 응답 계약을 사용한다.
작업이 없으면 404, 작업은 있지만 저장 본문이 없으면 `content: null`이다.
본문은 최대 50,000자를 응답하고 초과하면 `truncated: true`다. 조회 중 외부 URL/원본 파일에 접근하지 않는다.
수집 단계에서 잘린 상태가 조회까지 이어지려면 Backend가 요청의 `truncated`를 보존해 조회 응답에 반영해야 한다.
웹 본문이나 문서 업로드가 HTTP 403을 받으면 저장 거부를 표시한다. 웹 출처만 연결된 경우에는 팝업에서 출처 연결과 본문 저장 거부를 구분한다.

SQLite의 새 `record_browser_sources`·`record_document_sources` 테이블은 작업과 출처에 외래 키를 둔다.
출처 저장과 연결 삽입은 같은 트랜잭션이며 기존 DB의 작업·출처 행은 보존한다.
웹 작업의 1번 자료는 그 작업에 연결한 첫 번째 허용 URL이다. 파일 작업의 1번은 작업에 저장한 원본 경로다. 웹 수집이나 원본 경로 확인만으로 등록되며, 본문 추출이나 색인 완료를 기다리지 않는다. 원본 경로를 고치면 1번에도 수정한 경로가 표시된다. 웹 본문과 문서 본문 탭은 최신 출처의 본문을 표시한다.
같은 창 제목이라도 정제된 URL이 달라지면 새 작업을 시작해 이전 방문을 보존한다. 이때 서버는 HTTP 409와 `Retry-After: 2`, `X-ContextTrace-Visit-Start`를 반환한다. 확장은 기다렸다가 같은 탭·주소가 여전히 활성 상태이고 작업 시작 시각도 일치할 때만 새 ID로 한 번 다시 연결한다.
query/fragment만 다른 URL은 기존 정제 정책상 같은 URL이다.
기존 요청에서 작업 ID를 생략하면 자료만 저장하며 기존 데이터에 연결을 임의로 보충하지 않는다.

Backend의 새 수신 계약이 `context_id`를 사용하면 브라우저 전송부에서 위 활성 작업 조회로 확인한 실제 ID를 전달한다.
임의의 최신 기록은 연결 후보로 사용하지 않는다. ID가 없는 수집은 새 계약의 출처 미연결 경로를 사용한다.
PR #16 기반 확장의 전송 키는 `record_id`이며 새 계약의 전환은 Backend 연동 시 확인한다.

## 검증 범위

Python 통합 테스트는 실제 Uvicorn·QtNetwork·SQLite·DOCX 추출을 사용하고 OS 감지 입력만 가상화한다.
확장 테스트는 `node --test tests/browser/test_capture.mjs`로 실행한다(Node 22 이상).
잘림 표시와 저장 거부 변경은 Windows에서 관련 Python 테스트 96개와 확장 테스트 11개로 확인했다.
여기서는 Chrome API/HTTP 경계의 전송과 중단 처리를 검증하며, 설치된 Chrome/Edge 수동 동작 확인을 대체하지 않는다.
Windows 실제 창/탭 전환과 한글·배율 수동 검증은 별도로 남긴다.

# Phase 7 브라우저 출처 및 URL 설정 계약

저장된 페이지 본문과 수집 시각을 확인하는 후속 기능은 [Phase 8 웹 본문 계약](web-content-api.md)을 따른다.

Backend는 URL 규칙의 저장·복원, 브라우저 출처/본문 수신 차단, 조건·의미 검색/RAG 제외를 처리한다. 설치 파일과 ZIP의 Chrome/Edge 확장은 데스크톱에서 선택한 범위에 따라 자동으로 연결된다. [Windows 설치 안내](windows-exe.md) · [이력 연결 계약](history-source-linking.md)
기획의 `ContextRecord.url` 개념을 브라우저 종류·페이지 제목·URL을 가진 선택적 `browser` 객체로 구체화했다.
Windows 창 제목과 페이지 제목을 구분하고 기존 기록 응답을 유지하기 위한 구조다. 기획 원문과 저장 모델은 변경하지 않는다.

## 최근 작업의 브라우저 출처

기존 `GET /records/recent?limit=20`의 각 기록에 다음 선택 필드를 추가한다.
기존 envelope, 서비스 이름, `api_version: 1`, 시간/정렬/기록 ID 규칙은 [최근 기록 계약](recent-records-api.md)을 따른다.

```json
{
  "browser": {
    "browser": "chrome",
    "page_title": "가상 참고 자료",
    "url": "https://example.com/research"
  }
}
```

| 필드 | 규칙 |
|---|---|
| 기록의 `browser` | 생략/null이면 출처 없음 또는 서버 미제공. 객체이면 아래 세 필드 필수 |
| `browser.browser` | `chrome` 또는 `edge` |
| `browser.page_title` | 문자열. 빈 문자열은 `(제목 없음)` 표시 |
| `browser.url` | HTTP(S) URL 문자열 또는 null. 새 탭/내부 페이지/미지원 스킴은 null |

Client는 URL 원문을 일반 텍스트로 표시하며 창 제목에서 주소를 추정하지 않는다.
URL을 자동 실행하지 않고, 제목의 HTML 모양 문자열도 원문 그대로 표시한다.
선택 변경/새로고침/오류/연결 재확인에서는 이전 출처를 지운다.
잘못된 브라우저 객체/URL을 부분 표시하지 않고 기록 응답 전체를 실패 처리한다.

## 설치 마법사와 확장 연결

| 경로 | 호출자와 역할 |
|---|---|
| `POST /browser/setup/start` | 데스크톱이 설치 폴더의 `extension_id`와 선택한 `collect_urls`·`collect_body`를 보낸다. 10분간 유효한 1회용 코드를 발급하고 직전 요청을 무효화한다. |
| `GET /browser/setup` | 선택한 브라우저에 여는 로컬 안내 페이지. 코드는 주소의 fragment로 전달되며 안내 HTML에는 키가 없다. |
| `GET /browser/setup?extension={id}&manager=chrome` | 같은 프로필에 별도로 여는 확장 관리 안내다. Edge는 `manager=edge`를 사용한다. 코드 발급·교환이나 권한 변경 없이 해당 ID의 확장 0.4.4 이상이 이 탭을 관리 화면으로 전환한다. 전환되지 않으면 주소를 복사할 수 있다. |
| `POST /browser/setup/claim` | 등록한 확장의 Origin과 코드가 일치하면 해당 확장에만 로컬 연결 키, 수집 범위, 완료 확인용 영수증을 전달한다. |
| `POST /browser/setup/check` | 확장이 브라우저 설정을 저장하기 직전에 자신의 영수증으로 연결 요청이 아직 유효한지 검사한다. 진행 중이면 `claimed`를 반환하며 만료 시간은 연장하지 않는다. |
| `POST /browser/setup/complete` | 같은 확장이 브라우저에서 권한을 받은 결과와 영수증을 보낸다. |
| `GET /browser/setup/status` | 데스크톱이 `idle`, `waiting`, `claimed`, `complete`, `denied` 상태를 확인한다. |

시작·상태 조회는 `X-ContextTrace-Client: desktop` 헤더를 사용하고 브라우저 Origin은 거부한다. 연결 키를 수동으로 설정한 확장은 기존 `POST /browser/connection`으로 연결을 확인할 수 있다.

## URL 차단 설정

`GET /privacy` 및 모든 개인정보 PUT 응답의 `data.settings`에 `blocked_urls`를 추가한다.
생략/null은 기능 미지원, `[]`는 지원되지만 설정된 규칙 없음이다.

```json
{
  "paused": false,
  "blocked_processes": [],
  "clipboard_enabled": false,
  "blocked_urls": [
    {"kind": "domain", "value": "private.example.com"},
    {"kind": "prefix", "value": "https://example.com/private/"}
  ]
}
```

- `PUT /privacy/blocked-urls`는 `{"blocked_urls": [...]}`만 받는다. 다른 설정은 유지한다.
- 목록 전체를 교체하며 빈 배열은 URL 규칙 전체 해제다. 최대 100개, 규칙 객체는 `kind`/`value` 두 필드다.
- 기존 HTTP/JSON, loopback, 3초 timeout, `X-ContextTrace-Client: desktop` 헤더를 유지한다.
- 정상 응답은 적용된 전체 개인정보 상태다. 요청한 규칙과 응답 규칙이 같아야 Client가 적용 완료로 표시한다.
- 입력 오류는 Backend에서 HTTP 422 및 기존 오류 envelope로 반환해야 한다.
- 목록 입력·추가·선택 삭제는 Client 초안만 변경한다. `URL 차단 목록 적용`을 눌러야 PUT을 보낸다.
- 입력란에 주소가 남아 있으면 목록에 추가하거나 지우도록 안내한다. 입력란의 주소를 몰래 제외하고 저장하지 않는다.
- 폴링, 프로그램/클립보드/일시정지 변경, 재연결, 실패는 미적용 목록과 입력란을 보존한다.
- 오류/미지원/쓰기 중에는 적용을 잠근다. 실패한 PUT은 자동 재전송하지 않고 GET으로 상태를 확인한다.

## 입력 정규형과 차단 범위

다음 범위는 Backend가 적용하는 URL 차단 계약이다. 차단 판정은 Backend가 수행한다. Client는 입력을 정규화하고 서버가 확인한 규칙만 표시한다.
기록의 우클릭은 최신 목록을 읽고 해당 주소의 규칙만 추가한다. 그사이 규칙이 달라지면 서버는 HTTP 412를 반환하고 기존 목록을 유지한다. 규칙을 적용해도 이미 저장된 원문 행을 자동 삭제하지는 않는다. 차단 URL은 새 출처/본문 수집을 거부하고
최근 기록·작업/세션 자료·조건/의미 검색·RAG 결과에서 숨긴다. 실제 데이터 삭제는 사용자가 작업 삭제/전체 삭제를 명시적으로 실행해야 한다.

| `kind` | 입력 예 | Backend 적용 범위 |
|---|---|---|
| `domain` | `example.com` | 호스트가 정확히 같거나 `.` 경계의 하위 도메인. `a.example.com` 포함, `evil-example.com` 제외. 스킴·포트와 무관 |
| `exact` | `https://example.com/path?q=a#top` | 정규화한 전체 URL 일치. 게임플 공통 기사 경로를 차단한 기존 규칙은 그 경로의 기사 번호가 있는 주소에도 적용한다. |
| `prefix` | `https://example.com/private/` | 정규화한 URL이 입력값으로 시작. `/private`는 `/private-other`도 포함하므로 폴더 범위는 `/private/` 입력 |

입력 앞뒤 공백을 제거하고 도메인은 소문자 IDNA 표기로 통일한다.
도메인은 총 253자 이하, 각 label 1~63자, 영숫자/중간 하이픈만 허용한다.
스킴·포트·경로·와일드카드·끝의 점을 포함한 도메인 입력은 거부한다.

HTTP(S) URL은 최대 8,192자이며 호스트가 필수다. 인증 정보, 공백/제어 문자, `\`, `<`, `>`, `"`,
잘못된 `%` 인코딩, 잘못된 포트/괄호를 거부한다. 명시적 포트는 1~65535이며 IPv6 주소도 지원한다.
스킴/호스트를 소문자로, 국제화 호스트를 IDNA로, IPv6를 압축 표기로 통일한다.
기본 포트(http 80/https 443)를 생략하고 빈 경로는 `/`로 만든다.
경로/쿼리/fragment의 대소문자, percent encoding, query 순서는 바꾸지 않는다.
`prefix`에는 값이 있는 쿼리/fragment를 허용하지 않는다. 빈 `?`/`#` 구분자는 정규화 시 제거된다.
일반 regex, `*` 패턴, 경로 dot-segment/percent encoding 동치 변환은 이번 계약에 포함하지 않는다.
기록에서 추가한 규칙은 저장된 주소를 기준으로 한다. 수집할 때는 방문 주소와 저장 주소 양쪽에서 차단 규칙을 확인한다. 일반 주소는 쿼리·fragment를 제거한다. `gameple.co.kr`와 `www.gameple.co.kr`의 기본 포트 `/news/articleView.html`은 기사 식별에 필요한 `idxno` 하나만 보존한다. 값은 인코딩되지 않은 ASCII 숫자 1~20자리여야 하고, 중복 값과 추가 인자·fragment는 저장하지 않는다. 구버전에서 기사 번호를 잃은 자료는 원문 URL을 확인한 사용자가 **기사 주소 복구**로 해당 자료를 지정할 수 있다. [작업별 복구 방법](history-source-linking.md)

`youtube.com`, `www.youtube.com`, `m.youtube.com`의 HTTPS 기본 포트 `/watch`는 영상 식별자 `v` 하나만 보존한다. 값은 ASCII 영문·숫자·하이픈·밑줄로 이루어진 11자리여야 한다. 중복 키나 인코딩된 식별자는 저장하지 않는다. 두 서비스 모두 기존의 뷰어 경로 전체 주소 차단 규칙이 식별자를 포함한 주소에도 적용된다.

공개 식별자가 없으면 서버는 현재 방문에서만 쿼리와 fragment의 차이를 비교한다. `utm_` 접두사와 `gclid`, `fbclid`, `msclkid`는 비교에서 제외한다. 비교에 사용한 원문과 임시 HMAC 값은 DB에 남기지 않는다. 상세 주소를 생략한 경우에만 `GET /records/{id}/materials`의 해당 `web_pages` 항목에 `url_reduced: true`를 보낸다. 이전 버전에서 이미 누락된 상세 주소는 판별할 수 없다.

규칙은 `(kind, value)` 기준 중복 제거 및 문자열 오름차순으로 전송한다.
서버 응답은 이 정규형이어야 한다. 반대로 최근 기록의 URL은 유효성만 검사하고 표시 원문을 유지한다.
Python의 URL 분리 함수는 자체 검증기가 아니므로, 원문의 제어 문자 등을 파싱 전에 검사한다.
근거: [Python URL parsing security](https://docs.python.org/3/library/urllib.parse.html#url-parsing-security).

## 보호 상태와 호환성

URL 차단 규칙이 하나라도 있을 때 Chrome·Edge 작업은 아래 순서로 확정한다.

1. `GET /activity/current`는 URL 확인 전 창 제목을 가리고 `record_id: null`과 일회용 `pending_browser_id`(소문자 16진수 32자리)를 돌려준다.
   서버는 작업 행을 만들지 않고 제목 변경을 구별할 지문만 메모리에 둔다. `/privacy`에는 `allowed: false`, `reason: blocked_url`이 표시된다.
2. 확장 0.4.2 이상은 전경 탭에서 2초 체류를 확인한 뒤 `POST /browser/source`에 `record_id` 대신 `pending_browser_id`를 보낸다.
   `record_id`나 `context_id`와 함께 보내면 HTTP 422, 전경 창이나 표식이 바뀌었거나 체류가 부족하면 HTTP 409다.
   `POST /browser/visit`으로 새 탭 방문을 알리면 제목이 같아도 이전 표식을 폐기한다.
3. 서버는 받은 주소와 실제 저장할 주소 양쪽을 검사한다. 차단된 요청은 HTTP 403으로 거부하고 확장은 본문을 읽지 않는다.
   허용된 탭은 확장의 페이지 제목을 정제해 작업과 출처를 연결하고 `activity_record_id`를 반환한다. 이후 본문 요청에도 차단 규칙을 적용한다.

확장 미연결·권한 미부여 탭은 주소를 확인할 수 없어 자동 기록이 보류된다. 규칙이 있으면 두 브라우저 모두에서 복사 기록도 중지한다.
규칙이 없으면 기존 작업 ID 방식으로 동작한다. [개인정보 설정과 제한](privacy-api.md)을 참고한다.
전체 일시정지는 계속 최우선이며 `paused: true`와 `reason: paused`가 함께 와야 한다.
실제 일치 URL/민감 내용은 보호 상태 응답에 넣지 않는다.

새 Client는 Phase 5/6 응답의 선택 필드 누락을 지원한다. 반대 방향은 완전 호환이 아니다.
구형 Client는 새 `blocked_url` 사유를 알지 못하므로 보호 상태를 미확인으로 처리한다.
Backend가 이 사유를 제공할 때 Phase 7 Client를 함께 사용해야 한다.

## 실제 통합 조건

Browser에서 활성 탭/탭 변경/같은 탭의 URL 변경을 감지하고 Backend에서 Windows 작업과 연결해야 한다.
Backend는 입력을 독립적으로 검증하고, 정규화된 URL을 저장 전에 차단 검사해야 한다.
차단 페이지의 제목·주소·본문·연결된 민감 데이터가 기록/색인/RAG에 남지 않게 하는 처리는 Backend 책임이다.
Client의 문법 검증이나 정규화는 브라우저의 모든 URL 동치/우회 사례에 대한 보호 검증을 대신하지 않는다.
수동 확장·작업 ID 연결·저장소 재조회·URL 차단 규칙 API는 자동 테스트 범위다. 확장 설치 후 실제 Chrome/Edge에서의 수동 캡처·차단·일시정지·재조회와 새 탭/URL 변경 감지는 실제 환경에서 별도로 검증해야 한다.

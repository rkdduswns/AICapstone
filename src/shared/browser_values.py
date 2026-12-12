"""Client와 Backend가 브라우저 출처와 URL 형식을 같은 규칙으로 검증한다."""

import hashlib
import json
import re
from ipaddress import IPv6Address
from urllib.parse import SplitResult, unquote_plus, urlsplit, urlunsplit

from shared.browser import MAX_BLOCKED_URLS, MAX_URL_LENGTH, BrowserPage, UrlBlockRule


def normalize_domain(value: str) -> str:
    """한글 도메인을 IDNA로 통일하고 주소·포트·와일드카드가 섞인 입력을 거부한다."""
    try:
        domain = value.encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("올바른 도메인을 입력해 주세요. 예: example.com") from error
    if len(domain) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in domain.split(".")
    ):
        raise ValueError("도메인만 입력해 주세요. 주소·포트·*는 포함하지 않습니다.")
    return domain


def normalize_http_url(value: str) -> str:
    """HTTP(S) URL을 검사하고 스킴·호스트·기본 포트만 정규화한다.

    urlsplit은 검증기가 아니며 탭/개행을 지울 수 있어 원문을 먼저 검사한다.
    경로·쿼리·fragment의 대소문자와 percent encoding은 의미가 달라질 수 있으므로
    유지한다. 인증 정보가 있는 주소는 설정/화면으로 전달하지 않는다.
    """
    if (not value or len(value) > MAX_URL_LENGTH
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127
                   or char in '\\<>"' for char in value)
            or re.search(r"%(?![0-9a-fA-F]{2})", value)):
        raise ValueError("공백·제어 문자 없는 올바른 URL을 입력해 주세요.")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
        if (parts.scheme not in ("http", "https") or not host or parts.username is not None
                or parts.password is not None or port == 0 or parts.netloc.endswith(":")):
            raise ValueError("Invalid URL authority")
        # urlsplit은 IPv6 닫는 괄호 뒤의 임의 문자열을 hostname에서 버릴 수 있다.
        # 검사 없이 정규화하면 사용자가 입력한 주소가 다른 주소로 바뀌므로 거부한다.
        if parts.netloc.startswith("[") and not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parts.netloc):
            raise ValueError("Invalid bracketed authority")
        host = f"[{IPv6Address(host).compressed}]" if ":" in host else normalize_domain(host)
    except ValueError as error:
        raise ValueError("인증 정보 없는 http:// 또는 https:// 주소를 입력해 주세요.") from error
    if port is not None and port != (80 if parts.scheme == "http" else 443):
        host += f":{port}"
    return urlunsplit((parts.scheme, host, parts.path or "/", parts.query, parts.fragment))


def _is_article_viewer(parts: SplitResult) -> bool:
    return (parts.scheme in {"http", "https"}
            and parts.hostname in {"gameple.co.kr", "www.gameple.co.kr"}
            and parts.path == "/news/articleView.html"
            and parts.port in {None, 80 if parts.scheme == "http" else 443})


def article_query(parts: SplitResult) -> str:
    """게임플 기사 뷰어에서 문서를 지정하는 단일 숫자만 허용한다. 다른 쿼리는 저장하지 않는다."""
    if not _is_article_viewer(parts) or ";" in parts.query:
        return ""
    # 인코딩된 키가 같은 ID를 추가 지정하면 어느 기사를 가리키는지 단정할 수 없다.
    identifiers = [item for item in parts.query.split("&")
                   if unquote_plus(item.partition("=")[0]).casefold() == "idxno"]
    if len(identifiers) == 1 and re.fullmatch(r"idxno=[0-9]{1,20}", identifiers[0]):
        return identifiers[0]
    return ""


def article_viewer_without_id(url: str) -> str | None:
    """실제 기사 번호가 있는 주소에서 이전 버전이 보존했던 공통 뷰어 경로를 얻는다."""
    parts = urlsplit(url)
    return parts._replace(query="", fragment="").geturl() if article_query(parts) else None


def public_page_query(parts: SplitResult) -> str:
    """일반 검색어나 추적 인자 대신 지정된 호스트·경로의 공개 식별자 하나만 보존한다."""
    if (parts.scheme == "https" and parts.port in {None, 443}
            and parts.hostname in {"youtube.com", "www.youtube.com", "m.youtube.com"}
            and parts.path == "/watch" and ";" not in parts.query):
        # 중복 키와 인코딩된 변형을 함께 검사해 어떤 영상인지 모호한 주소는 제외한다.
        ids = [item for item in parts.query.split("&")
               if unquote_plus(item.partition("=")[0]).casefold() == "v"]
        if len(ids) == 1 and re.fullmatch(r"v=[a-zA-Z0-9_-]{11}", ids[0]):
            return ids[0]
    return article_query(parts)


def is_legacy_article_viewer(url: str) -> bool:
    """기사 번호가 빠진 과거 주소만 수동 복구 대상으로 표시한다."""
    try:
        normalize_http_url(url)
        parts = urlsplit(url)
        return _is_article_viewer(parts) and parts._replace(query="", fragment="").geturl() == url
    except (TypeError, ValueError):
        return False


def read_browser(value: object) -> BrowserPage | None:
    """선택적 브라우저 출처를 검사하고 서버가 보낸 원본 URL을 유지한다."""
    if value is None:
        return None
    if (not isinstance(value, dict) or value.get("browser") not in ("chrome", "edge")
            or not isinstance(value.get("page_title"), str) or "url" not in value):
        raise ValueError("Invalid browser source")
    url = value["url"]
    if url is not None:
        if not isinstance(url, str):
            raise ValueError("Invalid browser URL")
        normalize_http_url(url)
    return BrowserPage(value["browser"], value["page_title"], url)


def normalize_url_rule(kind: str, value: str) -> UrlBlockRule:
    """도메인·전체 URL·URL 시작 부분 차단 규칙을 공통 정규형으로 만든다."""
    if kind not in ("domain", "exact", "prefix") or not isinstance(value, str):
        raise ValueError("차단 방식과 주소를 확인해 주세요.")
    value = value.strip()
    normalized = normalize_domain(value) if kind == "domain" else normalize_http_url(value)
    if kind == "prefix" and ("?" in normalized or "#" in normalized):
        raise ValueError("URL 시작 부분에는 ? 뒤의 쿼리나 # 뒤의 위치를 넣지 않습니다.")
    return UrlBlockRule(kind, normalized)


def normalize_url_rules(rules: list[UrlBlockRule]) -> list[UrlBlockRule]:
    """중복 규칙을 제거하고 최대 개수 안에서 결정적인 순서로 반환한다."""
    if not isinstance(rules, list):
        raise ValueError("URL 차단 규칙 목록이 올바르지 않습니다.")
    normalized = set()
    for rule in rules:
        if not isinstance(rule, UrlBlockRule):
            raise ValueError("URL 차단 규칙이 올바르지 않습니다.")
        normalized.add(normalize_url_rule(rule.kind, rule.value))
    if len(normalized) > MAX_BLOCKED_URLS:
        raise ValueError(f"URL 차단 규칙은 최대 {MAX_BLOCKED_URLS}개입니다.")
    return sorted(normalized, key=lambda rule: (rule.kind, rule.value))


def url_rules_etag(rules: list[UrlBlockRule]) -> str:
    """정규화한 URL 규칙만 해시해 다른 설정·입력 순서에 독립적인 HTTP 태그를 만든다."""
    pairs = [(rule.kind, rule.value) for rule in normalize_url_rules(rules)]
    encoded = json.dumps(pairs, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return '"' + hashlib.sha256(encoded).hexdigest() + '"'

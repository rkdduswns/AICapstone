
"""Privacy controls for activity collection."""

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from shared.browser import UrlBlockRule
from shared.browser_values import article_query, article_viewer_without_id, normalize_http_url
from shared.records import valid_primary_path

SENSITIVE_PATTERNS = (
    re.compile(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?i)\b(access_token|refresh_token|token|api_key|password|secret)"
        r"\s*[=:]\s*[^&\s]+"
    ),
)


@dataclass
class PrivacyPolicy:
    """Control whether applications and window titles may be collected."""

    collection_paused: bool = False
    blocked_applications: set[str] = field(default_factory=set)
    redact_sensitive_titles: bool = True
    blocked_urls: list[UrlBlockRule] = field(default_factory=list)

    def is_blocked(self, application: str, process_name: str) -> bool:
        """Check blocked applications without case sensitivity."""
        blocked = {name.casefold() for name in self.blocked_applications}
        return (
            application.casefold() in blocked
            or process_name.casefold() in blocked
        )

    def is_blocked_url(self, url: str) -> bool:
        """원본 URL을 정규화해 도메인·전체 주소·접두 규칙을 일관되게 판정한다."""
        try:
            normalized = normalize_http_url(url)
        except (TypeError, ValueError):
            # 잘못된 주소는 새 수집과 기존 검색 모두에서 허용하지 않는다.
            return True
        parsed = urlsplit(normalized)
        hostname = (parsed.hostname or "").casefold()
        viewer_url = article_viewer_without_id(normalized)
        for rule in self.blocked_urls:
            if rule.kind == "domain":
                if hostname == rule.value or hostname.endswith("." + rule.value):
                    return True
            elif rule.kind == "exact" and rule.value in (normalized, viewer_url):
                return True
            elif rule.kind == "prefix" and normalized.startswith(rule.value):
                return True
        return False

    def visible_original_path(self, path: str | None) -> str | None:
        """실제 원본 경로 필드에 남은 값만 검증한다. 조회를 위해 파일을 열지는 않는다."""
        return path if valid_primary_path(path) and not self.contains_sensitive_data(path) else None

    def visible_browser_url(self, browser: str, url: str) -> str | None:
        """예전 웹 자료도 수집 때와 같은 프로그램·원문 URL·정제 URL 규칙으로 확인한다."""
        apps = {"chrome": ("Google Chrome", "chrome.exe"), "edge": ("Microsoft Edge", "msedge.exe")}
        if browser not in apps or self.is_blocked(*apps[browser]) or self.is_blocked_url(url):
            return None
        try:
            safe_url = self.sanitize_browser_url(url)
        except ValueError:
            return None
        return None if safe_url != url and self.is_blocked_url(safe_url) else safe_url

    def sanitize_title(self, title: str) -> str:
        """Redact common sensitive values from a window title."""
        if not self.redact_sensitive_titles:
            return title

        result = title
        for pattern in SENSITIVE_PATTERNS:
            result = pattern.sub("[REDACTED]", result)
        return result

    def sanitize_browser_url(self, url: str) -> str:
        """Remove URL components that may expose private browsing information."""
        if not url or len(url) > 4096:
            raise ValueError("URL is empty or too long")

        try:
            parsed = urlsplit(url.strip())
            if parsed.scheme.lower() not in {"http", "https"}:
                raise ValueError("Only HTTP and HTTPS URLs are allowed")

            hostname = parsed.hostname
            if not hostname:
                raise ValueError("URL must include a hostname")

            port = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid browser URL") from exc

        # 인증 정보·추적 값·fragment를 제외하되, 주소 자체에 필요한 공개 기사 번호는 보존한다.
        if ":" in hostname and not hostname.startswith("["):
            hostname = f"[{hostname}]"

        netloc = hostname
        if port is not None:
            netloc = f"{netloc}:{port}"

        sanitized = urlunsplit(
            (
                parsed.scheme.lower(),
                netloc,
                parsed.path,
                article_query(parsed),
                "",
            )
        )

        if self.contains_sensitive_data(sanitized):
            raise ValueError("URL contains potentially sensitive information")

        return sanitized
    
    def contains_sensitive_data(self, text: str) -> bool:
        """Check text for known sensitive-data patterns."""
        return any(pattern.search(text) for pattern in SENSITIVE_PATTERNS)

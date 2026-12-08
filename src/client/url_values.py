"""URL 입력과 서버 데이터의 형태만 검증한다. 실제 차단 여부는 Backend가 판단한다."""

from dataclasses import asdict

from shared.browser import MAX_BLOCKED_URLS, UrlBlockRule
from shared.browser_values import (
    normalize_url_rule,
    normalize_url_rules,
)
from shared.browser_values import (
    read_browser as read_browser,
)


def normalize_rule(kind: str, value: str) -> UrlBlockRule:
    """공통 URL 검증기를 사용해 한 규칙을 정규화한다."""
    return normalize_url_rule(kind, value)


def normalize_rules(rules: list[UrlBlockRule]) -> list[UrlBlockRule]:
    """공통 URL 검증기로 중복 제거·정렬·개수 제한을 적용한다."""
    return normalize_url_rules(rules)


def read_url_rules(value: object) -> list[UrlBlockRule] | None:
    """구형 서버의 생략/null은 미지원이다. 지원 응답은 정규화된 목록이어야 한다."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_BLOCKED_URLS:
        raise ValueError("Invalid URL rules")
    rules = []
    for row in value:
        if not isinstance(row, dict) or set(row) != {"kind", "value"}:
            raise ValueError("Invalid URL rule")
        rules.append(normalize_rule(row["kind"], row["value"]))
    rules = normalize_rules(rules)
    if [asdict(rule) for rule in rules] != value:
        raise ValueError("Noncanonical URL rules")
    return rules

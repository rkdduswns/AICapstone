"""브라우저 출처와 URL 차단 설정의 데이터 계약. 수집·차단 판정은 포함하지 않는다."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

MAX_BLOCKED_URLS = 100
MAX_URL_LENGTH = 8192
UrlRuleKind = Literal["domain", "exact", "prefix"]


def browser_token_path(db_path: Path | None = None) -> Path:
    """일반 실행과 별도 DB 실행에서 사용하는 브라우저 연결 키의 위치를 구한다."""
    directory = db_path.parent if db_path is not None else Path.home() / ".contexttrace"
    return directory / "browser-token"


@dataclass(frozen=True)
class BrowserPage:
    """작업에 연결된 브라우저 출처. 내부/빈 탭은 제목을 유지하고 URL만 None이다."""

    browser: Literal["chrome", "edge"]
    page_title: str
    url: str | None


@dataclass(frozen=True)
class UrlBlockRule:
    """도메인, 전체 URL, URL 시작 부분 중 사용자가 선택한 차단 범위."""

    kind: UrlRuleKind
    value: str

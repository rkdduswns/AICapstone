"""Shared request and response contracts for evidence-grounded RAG."""

import ipaddress
import re
from dataclasses import dataclass
from typing import Literal

from shared.protocol import API_VERSION, SERVICE_NAME
from shared.search_data import SourceMetadata

RAG_PATH = "/records/answer"
AI_STATUS_PATH = "/ai/status"

MAX_RAG_QUERY_LENGTH = 500
MAX_RAG_EVIDENCE_COUNT = 5
MAX_RAG_EVIDENCE_TEXT_LENGTH = 4000
MIN_RAG_EVIDENCE_SIMILARITY = 0.35

RAGSourceKind = Literal["web", "document"]


_OLLAMA_ENDPOINT = re.compile(r"http://(localhost|[0-9.]+|\[[0-9a-f:.]+\])(?::([0-9]{1,5}))?/*",
                              re.ASCII | re.IGNORECASE)


def normalize_ollama_endpoint(value: object) -> str:
    """답변 요청과 Windows 설치 도우미가 동일한 로컬 HTTP 서버만 사용하도록 주소를 검증한다."""
    match = _OLLAMA_ENDPOINT.fullmatch(value) if isinstance(value, str) else None
    error = "Ollama must use a local loopback address."
    if not match:
        raise ValueError(error)
    host, port = match.groups()
    if host.lower() != "localhost":
        try:
            address = ipaddress.ip_address(host.strip("[]"))
        except ValueError as exc:
            raise ValueError(error) from exc
        if not address.is_loopback or (address.version == 6) != host.startswith("["):
            raise ValueError(error)
    if port is not None and not 1 <= int(port) <= 65535:
        raise ValueError(error)
    return f"http://{host.lower()}" + (f":{int(port)}" if port else "")


@dataclass(frozen=True)
class AIModelStatus:
    """설정한 로컬 답변 모델의 설치 여부와 확인 결과만 전달한다."""

    status: Literal["ready", "missing", "unreachable", "unknown"]
    model: str | None
    service: str = SERVICE_NAME
    api_version: int = API_VERSION


@dataclass(frozen=True)
class RAGRequest:
    """Natural-language question with optional search filters."""

    query: str
    process_name: str = ""
    source_type: Literal["all", "web", "document", "pdf", "docx"] = "all"
    active_from: str | None = None
    active_before: str | None = None
    limit: int = MAX_RAG_EVIDENCE_COUNT


@dataclass(frozen=True)
class RAGEvidence:
    """A verified source passage selected for answer generation."""

    id: str
    source_kind: RAGSourceKind
    title: str
    text: str
    similarity: float
    chunk_index: int
    captured_at: str
    url: str | None = None
    file_path: str | None = None
    content_truncated: bool = False
    # 실제 작업이 없는 독립 웹 수집에는 ID를 만들어 넣지 않는다.
    context_id: str | None = None
    source: SourceMetadata | None = None


@dataclass(frozen=True)
class RAGAnswer:
    """Generated answer and the evidence IDs cited by the generator."""

    text: str
    evidence_ids: list[str]


@dataclass(frozen=True)
class RAGResults:
    """Answer, evidence sources, and insufficient-evidence status."""

    request: RAGRequest
    answer: str
    evidence: list[RAGEvidence]
    insufficient_evidence: bool
    service: str = SERVICE_NAME
    api_version: int = API_VERSION


@dataclass(frozen=True)
class RAGResponse:
    """Standard API envelope for a RAG response."""

    data: RAGResults
    ok: Literal[True] = True
    error: None = None

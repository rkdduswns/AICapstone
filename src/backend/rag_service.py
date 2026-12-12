
"""Evidence selection and orchestration for retrieval-augmented generation."""

import math
import re
from dataclasses import replace
from pathlib import PureWindowsPath
from typing import Protocol

from backend.activity_store import ActivityStore
from backend.embedding import EmbeddingService
from backend.privacy import PrivacyPolicy
from shared.rag import (
    MAX_RAG_EVIDENCE_COUNT,
    MAX_RAG_EVIDENCE_TEXT_LENGTH,
    MIN_RAG_EVIDENCE_SIMILARITY,
    RAGAnswer,
    RAGEvidence,
    RAGRequest,
    RAGResults,
)
from shared.search_data import DocumentChunk


class AnswerGenerationError(RuntimeError):
    """검색된 근거를 전송한 뒤 모델 호출 또는 생성 결과 검증에 실패했다."""


class MissingAnswerModel(AnswerGenerationError):
    """로컬 모델 서버에 설정한 답변 모델이 설치되지 않았다."""


class AnswerGenerator(Protocol):
    """Model-independent interface for generating grounded answers."""

    def generate(
        self,
        query: str,
        evidence: list[RAGEvidence],
    ) -> RAGAnswer:
        """Generate an answer using only the supplied evidence."""
        ...


class RAGService:
    """Retrieve, validate, and assemble evidence before answer generation."""

    def __init__(
        self,
        store: ActivityStore,
        embedding_service: EmbeddingService,
        answer_generator: AnswerGenerator,
        privacy_policy: PrivacyPolicy,
    ) -> None:
        self.store = store
        self.embedding_service = embedding_service
        self.answer_generator = answer_generator
        self.privacy_policy = privacy_policy

    @staticmethod
    def _normalize_text(text: str) -> str:
        """Normalize whitespace for exact duplicate detection."""
        return re.sub(r"\s+", " ", text).strip().casefold()

    @staticmethod
    def _source_details(
        hit: dict,
    ) -> tuple[str, str, str | None, str | None]:
        """Resolve source identity and display metadata from a search hit."""
        record = hit["record"]

        if record.browser is not None:
            return (
                "web",
                record.browser.page_title or record.window_title,
                record.browser.url,
                None,
            )

        if record.document is not None:
            file_path = record.document.file_path

            return (
                "document",
                file_path.replace("\\", "/").rsplit("/", 1)[-1],
                None,
                file_path,
            )

        raise ValueError("Search hit has no supported source")

    def _allowed(self, passage: DocumentChunk) -> bool:
        """모델 호출 직전과 응답 직전에 원문 전체와 출처를 현재 보호 규칙에 대조한다."""
        source = passage.source
        policy = self.privacy_policy
        if not all(isinstance(value, str) and value.strip()
                   for value in (source.application, source.process_name, passage.text)):
            return False
        if policy.is_blocked(source.application, source.process_name) or policy.contains_sensitive_data(passage.text):
            return False
        original = source.original_file_path
        if original is not None and (not isinstance(original, str) or policy.contains_sensitive_data(original)):
            return False
        if source.kind == "web" and source.browser and source.document is None:
            # 이전 형식의 원본 URL과 현재 표시할 URL을 모두 최신 차단 규칙과 대조한다.
            return policy.visible_browser_url(source.browser.browser, source.browser.url) is not None
        if source.kind == "document" and source.document and source.browser is None:
            path = source.document.file_path
            return isinstance(path, str) and bool(path.strip()) and not policy.contains_sensitive_data(path)
        return False

    def _select_evidence(
        self,
        hits: list[dict],
        passages: dict[str, DocumentChunk],
        limit: int,
    ) -> list[RAGEvidence]:
        """Load full passages, remove duplicates, and recheck privacy."""
        selected: list[RAGEvidence] = []
        seen_chunks: set[str] = set()
        seen_content: set[tuple[str, str]] = set()

        for hit in hits:
            if len(selected) >= limit:
                break

            chunk_id = hit.get("chunk_id")

            if (
                not isinstance(chunk_id, str)
                or not chunk_id.strip()
                or chunk_id in seen_chunks
            ):
                continue

            similarity = hit.get("similarity")

            if (
                isinstance(similarity, bool)
                or not isinstance(similarity, (int, float))
                or not math.isfinite(float(similarity))
                or similarity < MIN_RAG_EVIDENCE_SIMILARITY
            ):
                continue

            try:
                source_kind, title, url, file_path = self._source_details(
                    hit
                )
            except (KeyError, AttributeError, TypeError, ValueError):
                continue

            if not isinstance(title, str) or not title.strip():
                continue

            if url is not None:
                if self.privacy_policy.is_blocked_url(url):
                    continue
                try:
                    url = self.privacy_policy.sanitize_browser_url(url)
                except (TypeError, ValueError):
                    continue

                if not isinstance(url, str) or not url:
                    continue

            if file_path is not None:
                if not isinstance(file_path, str) or not file_path.strip():
                    continue

                # Do not pass sensitive local paths to the generator.
                if self.privacy_policy.contains_sensitive_data(file_path):
                    file_path = None

            passage = passages.get(chunk_id)
            if passage is None or not self._allowed(passage):
                continue
            full_text, upload_name = passage.text, passage.citation_title
            if source_kind == "document" and upload_name is not None:
                # 관리 복사본의 무작위 이름 대신, 같은 문서 ID에서 확인한 단일 파일명만 인용한다.
                name = PureWindowsPath(upload_name) if isinstance(upload_name, str) else None
                if (name and name.name == upload_name and len(upload_name) <= 255
                        and name.suffix.lower() == "." + hit["record"].document.file_type
                        and not any(ord(c) < 32 or ord(c) == 127 or c in '<>:"|?*' for c in upload_name)
                        and not self.privacy_policy.contains_sensitive_data(upload_name)):
                    title = upload_name
                else:
                    title = "저장된 문서"

            record = hit["record"]
            # 검색과 조각 조회 사이에 다른 작업으로 재연결된 후보는 인용하지 않는다.
            if (passage.context_id != hit.get("context_id")
                    or passage.chunk_index != hit.get("chunk_index")
                    or passage.source.kind != source_kind
                    or passage.source.captured_at != hit["source"].captured_at
                    or passage.source.application != record.application
                    or passage.source.process_name != record.process_name):
                continue

            safe_title = self.privacy_policy.sanitize_title(title)

            if not isinstance(safe_title, str) or not safe_title.strip():
                continue

            source_identity = (
                url
                or file_path
                or str(record.id)
            )

            normalized = self._normalize_text(full_text)
            duplicate_key = (
                source_identity.casefold(),
                normalized,
            )

            if duplicate_key in seen_content:
                continue

            chunk_index = hit.get("chunk_index")

            if (
                isinstance(chunk_index, bool)
                or not isinstance(chunk_index, int)
                or chunk_index < 0
            ):
                continue

            seen_chunks.add(chunk_id)
            seen_content.add(duplicate_key)

            selected.append(
                RAGEvidence(
                    id=chunk_id,
                    source_kind=source_kind,
                    title=safe_title,
                    text=full_text[:MAX_RAG_EVIDENCE_TEXT_LENGTH],
                    similarity=float(similarity),
                    chunk_index=chunk_index,
                    captured_at=record.last_active_at,
                    url=url,
                    file_path=file_path,
                    content_truncated=(
                        bool(hit.get("content_truncated"))
                        or len(full_text) > MAX_RAG_EVIDENCE_TEXT_LENGTH
                    ),
                )
            )

        return selected

    def answer(self, request: RAGRequest) -> RAGResults:
        """모델에 보낸 자료 하나라도 달라지면 그 자료를 사용했을 수 있는 답변 전체를 폐기한다."""
        if not isinstance(request.query, str):
            raise ValueError("query must be a string")

        query = request.query.strip()

        if not query or len(query) > 500:
            raise ValueError(
                "query must contain between 1 and 500 characters"
            )

        if self.privacy_policy.contains_sensitive_data(query):
            raise ValueError("query contains sensitive information")

        if (
            isinstance(request.limit, bool)
            or not isinstance(request.limit, int)
            or not 1 <= request.limit <= MAX_RAG_EVIDENCE_COUNT
        ):
            raise ValueError(
                f"limit must be between 1 and {MAX_RAG_EVIDENCE_COUNT}"
            )

        if not isinstance(request.process_name, str):
            raise ValueError("process_name must be a string")

        if len(request.process_name) > 255:
            raise ValueError("process_name is too long")

        # 수집한 주소나 경로만 있는 경우는 검색할 본문이 없으므로 모델을 로드하지 않는다.
        if not self.store.has_indexed_body(self.embedding_service.model_name):
            return RAGResults(
                request=request,
                answer=("답변 근거로 검색할 본문이 없어 Ollama를 호출하지 않았습니다. "
                        "브라우저 확장에서 사이트 본문 저장을 켜거나 작업에 PDF·DOCX를 연결해 주세요."),
                evidence=[],
                insufficient_evidence=True,
            )

        query_vector = self.embedding_service.embed_query(
            query,
            privacy_policy=self.privacy_policy,
        )

        hits, _ = self.store.search_semantic_chunks(
            query_vector,
            model_name=self.embedding_service.model_name,
            process_name=request.process_name,
            source_type=request.source_type,
            active_from=request.active_from,
            active_before=request.active_before,
            sort="relevance",
            limit=20,
            privacy_policy=self.privacy_policy,
        )

        passages = self.store.get_answer_passages([hit["chunk_id"] for hit in hits])
        evidence = self._select_evidence(hits, passages, limit=request.limit)

        if not evidence:
            return RAGResults(
                request=request,
                answer="저장된 본문에서 이 질문에 맞는 근거를 찾지 못해 Ollama를 호출하지 않았습니다.",
                evidence=[],
                insufficient_evidence=True,
            )

        try:
            generated = self.answer_generator.generate(query, list(evidence))
        except AnswerGenerationError:
            raise
        except (RuntimeError, OSError) as exc:
            raise AnswerGenerationError("Answer generation failed") from exc

        if not isinstance(generated, RAGAnswer):
            raise AnswerGenerationError("answer generator must return RAGAnswer")

        if not isinstance(generated.text, str):
            raise AnswerGenerationError("generated answer text must be a string")

        if not isinstance(generated.evidence_ids, list):
            raise AnswerGenerationError("evidence_ids must be a list")

        if any(
            not isinstance(item, str)
            for item in generated.evidence_ids
        ):
            raise AnswerGenerationError("evidence_ids must contain only strings")

        allowed_ids = {item.id for item in evidence}
        cited_ids = list(dict.fromkeys(generated.evidence_ids))

        # Reject references that do not belong to retrieved evidence.
        if any(item not in allowed_ids for item in cited_ids):
            raise AnswerGenerationError("answer contains an unknown evidence reference")

        answer_text = generated.text.strip()

        if not answer_text:
            raise AnswerGenerationError("answer generator returned empty text")

        # URLs belong in verified evidence metadata, not generated prose.
        if re.search(r"https?://", answer_text, re.IGNORECASE):
            raise AnswerGenerationError("generated answer must not contain URLs")

        # 인용하지 않은 입력도 답변에 섞일 수 있다. 근거 부족 시 열람할 원문에도 같은 기준을 적용한다.
        current = self.store.get_answer_passages([item.id for item in evidence])
        if any(current.get(item.id) != passages[item.id] or not self._allowed(passages[item.id])
               for item in evidence):
            return RAGResults(request, "근거가 변경되어 답변을 표시할 수 없습니다. 다시 검색해 주세요.", [], True)

        # 모델에 전달하지 않은 작업 ID와 시각은 정책 검사를 거친 검색 결과에서만 보완한다.
        sources = {hit["chunk_id"]: hit["source"] for hit in hits}
        related = [
            replace(item, context_id=current[item.id].context_id,
                    source=sources[item.id], captured_at=sources[item.id].captured_at)
            for item in evidence
        ]
        if not cited_ids:
            return RAGResults(
                request=request,
                answer="Ollama가 검색된 본문에서 답을 확인하지 못했습니다. 관련 본문을 직접 확인해 보세요.",
                evidence=related,
                insufficient_evidence=True,
            )

        return RAGResults(
            request=request,
            answer=answer_text,
            evidence=[item for item in related if item.id in cited_ids],
            insufficient_evidence=False,
        )

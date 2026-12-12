
"""Integration tests for the evidence-grounded RAG API."""

from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

import pytest
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.app import create_app
from backend.ollama_answer_generator import OllamaAnswerGenerator
from backend.privacy import PrivacyPolicy
from shared.activity import ActiveWindow
from shared.document import LocalDocument
from shared.protocol import API_VERSION, SERVICE_NAME
from shared.rag import AI_STATUS_PATH, RAGAnswer
from shared.search_data import DocumentChunk, SourceMetadata

MODEL_NAME = "intfloat/multilingual-e5-small"


class FakeEmbeddingService:
    """Deterministic query embedding without downloading the E5 model."""

    model_name = MODEL_NAME

    def __init__(self):
        self.queries: list[str] = []

    def embed_query(self, text: str, privacy_policy=None) -> list[float]:
        self.queries.append(text)
        if privacy_policy is not None and privacy_policy.contains_sensitive_data(text):
            raise ValueError("query contains sensitive information")
        return [1.0] + [0.0] * 383


class FakeAnswerGenerator:
    """Return an answer that cites the evidence supplied by the RAG service."""

    def __init__(self, *, should_fail: bool = False):
        self.should_fail = should_fail
        self.queries: list[str] = []
        self.evidence_ids: list[str] = []

    def generate(self, query, evidence) -> RAGAnswer:
        self.queries.append(query)
        self.evidence_ids = [item.id for item in evidence]

        if self.should_fail:
            raise RuntimeError("answer generation failed")

        if not evidence:
            return RAGAnswer(
                text="근거만으로 질문에 답하기 어렵습니다.",
                evidence_ids=[],
            )

        return RAGAnswer(
            text="문서에 따르면 데이터베이스 인덱싱은 검색 성능을 개선합니다.",
            evidence_ids=[evidence[0].id],
        )


def _add_document(
    store: ActivityStore,
    tmp_path,
    *,
    name: str = "database-notes.pdf",
    upload_name: str | None = None,
    text: str = (
        "Database indexing improves query performance "
        "by reducing the amount of data scanned."
    ),
    process: str = "Code.exe",
) -> int:
    captured_at = "2026-11-10T10:00:00+00:00"

    context_id = store.save_record(
        window=ActiveWindow(
            application=(
                "Visual Studio Code"
                if process == "Code.exe"
                else "Google Chrome"
            ),
            process_name=process,
            process_id=1234,
            window_title=f"Opened {name}",
        ),
        started_at="2026-11-10T09:00:00+00:00",
        ended_at=captured_at,
        active_duration_ms=60_000,
    )

    path = tmp_path / name
    document_id = store.save_document_record(
        file_path=path,
        extracted_text=text,
        captured_at=captured_at,
        context_id=context_id,
        file_name=upload_name,
        stored_file_path=str(path) if upload_name else None,
    )

    metadata = SourceMetadata(
        kind="document",
        application=(
            "Visual Studio Code"
            if process == "Code.exe"
            else "Google Chrome"
        ),
        process_name=process,
        window_title=f"Opened {name}",
        started_at="2026-11-10T09:00:00+00:00",
        last_active_at=captured_at,
        captured_at=captured_at,
        content_truncated=False,
        document=LocalDocument(
            file_path=str(path.resolve()),
            file_type=path.suffix.lstrip("."),
        ),
    )

    chunk = DocumentChunk(
        id=f"chunk-{document_id}",
        context_id=str(context_id),
        chunk_index=0,
        text=text,
        source=metadata,
    )

    store.save_search_source_from_models(
        context_id=context_id,
        source_metadata=metadata,
        chunks=[chunk],
        document_id=document_id,
        embeddings=[[1.0] + [0.0] * 383],
    )

    return document_id


def _client(
    store: ActivityStore,
    *,
    policy: PrivacyPolicy | None = None,
    generator: FakeAnswerGenerator | None = None,
):
    return TestClient(
        create_app(
            activity_store=store,
            browser_token="test-browser-token",
            privacy_policy=policy,
            embedding_service=FakeEmbeddingService(),
            answer_generator=generator or FakeAnswerGenerator(),
        )
    )


def test_ai_status_reads_tags_only_on_request_and_skips_injected_generators(tmp_path):
    """일반 상태 확인과 대역 실행은 실제 PC의 Ollama에 접근하지 않는다."""
    store = ActivityStore(tmp_path / "activity.db")
    with patch("backend.ollama_answer_generator.urlopen") as opened:
        unknown = _client(store).get(AI_STATUS_PATH).json()
        assert unknown == {"ok": True, "data": {"status": "unknown", "model": None,
                          "service": SERVICE_NAME, "api_version": API_VERSION}, "error": None}
        client = _client(store, generator=OllamaAnswerGenerator(base_url="http://127.0.0.1:11779", model="example:3b"))
        assert client.get("/health").status_code == 200
        opened.assert_not_called()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"models":[{"name":"example:3b"}]}'
        opened.return_value = response
        result = client.get(AI_STATUS_PATH).json()
        assert result["data"] == {"status": "ready", "model": "example:3b",
                                  "service": SERVICE_NAME, "api_version": API_VERSION,
                                  "endpoint": "http://127.0.0.1:11779"}
        opened.assert_called_once()


def test_rag_api_returns_answer_and_actual_evidence(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    document_id = _add_document(store, tmp_path)
    generator = FakeAnswerGenerator()

    response = _client(store, generator=generator).post(
        "/records/answer",
        json={"query": "How does database indexing improve performance?"},
    )

    assert response.status_code == 200

    data = response.json()["data"]
    assert data["answer"] == (
        "문서에 따르면 데이터베이스 인덱싱은 검색 성능을 개선합니다."
    )
    assert data["insufficient_evidence"] is False
    assert len(data["evidence"]) == 1
    assert data["evidence"][0]["id"] == f"chunk-{document_id}"
    assert data["evidence"][0]["source_kind"] == "document"
    assert data["evidence"][0]["title"] == "database-notes.pdf"
    assert generator.queries == [
        "How does database indexing improve performance?"
    ]
    assert generator.evidence_ids == [f"chunk-{document_id}"]


@pytest.mark.parametrize(("upload_name", "expected"), [
    ("촬영 계획서.docx", "촬영 계획서.docx"),
    ("촬영-alice@example.com.docx", "저장된 문서"),
    (r"C:\다른 폴더\제목.docx", "저장된 문서"),
])
def test_rag_managed_copy_cites_actual_safe_upload_name(tmp_path, upload_name, expected):
    """원본 위치를 제공하지 않은 업로드도 실제 문서 이름을 모델과 화면에 전달한다."""
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(store, tmp_path, name="adfb3e429e124a0e94ff.docx", upload_name=upload_name,
                  text="기말 티저는 강의동 스튜디오에서 촬영한다.")
    generator = Mock()
    generator.generate.side_effect = lambda q, evidence: RAGAnswer("강의동 스튜디오입니다.", [evidence[0].id])
    result = _client(store, generator=generator).post("/records/answer", json={"query": "티저 촬영 장소는?"})
    assert result.status_code == 200
    evidence = result.json()["data"]["evidence"][0]
    assert evidence["title"] == expected
    assert evidence["source"]["original_file_path"] is None
    assert generator.generate.call_args.args[1][0].title == expected


def test_rag_api_explains_missing_body_and_skips_models_for_title_only_history(tmp_path):
    """작업 제목만 수집한 PC에서는 E5와 Ollama를 호출하지 않고 본문 저장 방법을 안내한다."""
    store = ActivityStore(tmp_path / "activity.db")
    generator = FakeAnswerGenerator()
    store.save_record(ActiveWindow("Editor", "editor.exe", 12, "촬영 회의록"),
                      "2026-12-08T10:00:00Z", "2026-12-08T10:02:00Z", 120000)

    client = _client(store, generator=generator)
    response = client.post(
        "/records/answer",
        json={"query": "회의록에 나온 촬영 장소는 어디야?"},
    )

    assert response.status_code == 200

    data = response.json()["data"]
    assert data["insufficient_evidence"] is True
    assert data["evidence"] == []
    assert "검색할 본문이 없어 Ollama를 호출하지 않았습니다" in data["answer"]
    assert "PDF·DOCX" in data["answer"]
    assert client.app.state.embedding_service.queries == []
    assert generator.queries == []
    assert generator.evidence_ids == []


def test_rag_api_excludes_blocked_applications(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(store, tmp_path)
    policy = PrivacyPolicy(
        blocked_applications={"visual studio code"},
    )
    generator = FakeAnswerGenerator()

    response = _client(
        store,
        policy=policy,
        generator=generator,
    ).post(
        "/records/answer",
        json={"query": "database indexing"},
    )

    assert response.status_code == 200

    data = response.json()["data"]
    assert data["insufficient_evidence"] is True
    assert data["evidence"] == []
    assert generator.queries == []


def test_rag_api_rejects_sensitive_query(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")

    response = _client(store).post(
        "/records/answer",
        json={"query": "Contact alice@example.com"},
    )

    assert response.status_code == 422


def test_rag_api_rejects_invalid_query_and_time_range(tmp_path):
    client = _client(ActivityStore(tmp_path / "activity.db"))

    empty_query = client.post(
        "/records/answer",
        json={"query": "   "},
    )
    invalid_range = client.post(
        "/records/answer",
        json={
            "query": "valid query",
            "active_from": "2026-11-11T10:00:00+00:00",
            "active_before": "2026-11-10T10:00:00+00:00",
        },
    )
    naive_datetime = client.post(
        "/records/answer",
        json={
            "query": "valid query",
            "active_from": "2026-11-10T10:00:00",
        },
    )

    assert empty_query.status_code == 422
    assert invalid_range.status_code == 422
    assert naive_datetime.status_code == 422


def test_rag_api_rejects_invalid_source_type_and_limit(tmp_path):
    client = _client(ActivityStore(tmp_path / "activity.db"))

    invalid_source = client.post(
        "/records/answer",
        json={
            "query": "valid query",
            "source_type": "image",
        },
    )
    invalid_limit = client.post(
        "/records/answer",
        json={
            "query": "valid query",
            "limit": 0,
        },
    )

    assert invalid_source.status_code == 422
    assert invalid_limit.status_code == 422


def test_rag_api_distinguishes_generation_failure_from_index_failure(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(store, tmp_path)
    generator = FakeAnswerGenerator(should_fail=True)

    response = _client(store, generator=generator).post(
        "/records/answer",
        json={"query": "database indexing"},
    )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "OLLAMA_GENERATION_FAILED"
    assert generator.queries == ["database indexing"]


def test_ollama_declines_with_evidence_or_reports_missing_model(tmp_path):
    """자료 검색 후 모델이 근거를 인용하지 않은 경우와 모델 미설치를 구분한다."""
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(store, tmp_path, text="촬영 장소는 강의동 3층 스튜디오로 정했다.")
    question = {"query": "촬영 장소는 어디야?"}
    generator = Mock()
    generator.generate.return_value = RAGAnswer("판단할 수 없습니다.", [])
    response = _client(store, generator=generator).post("/records/answer", json=question)
    assert response.status_code == 200
    assert response.json()["data"]["insufficient_evidence"] is True
    assert "Ollama가 검색된 본문에서" in response.json()["data"]["answer"]
    related = response.json()["data"]["evidence"]
    assert len(related) == 1 and "강의동 3층" in related[0]["text"]
    assert related[0]["context_id"] == "1" and related[0]["source"]["kind"] == "document"
    generator.generate.assert_called_once()

    ollama_client = _client(store, generator=OllamaAnswerGenerator())
    with patch("backend.ollama_answer_generator.urlopen",
               side_effect=HTTPError("http://127.0.0.1/api/chat", 404, "Not Found", {}, None)):
        response = ollama_client.post("/records/answer", json=question)
    assert response.status_code == 424
    assert response.json()["error"]["code"] == "OLLAMA_MODEL_UNAVAILABLE"


@pytest.mark.parametrize("change", ["delete", "block", "replace", "relink"])
@pytest.mark.parametrize("citation", ["both", "time_only", "none"])
def test_rag_invalidates_entire_response_if_any_model_input_changes(tmp_path, change, citation):
    """모델이 장소 문서를 인용하지 않아도 답변·열람 후보 어디에도 변경 전 자료를 남기지 않는다."""
    store = ActivityStore(tmp_path / "activity.db")
    place = _add_document(store, tmp_path, name="place.pdf", text="집결지는 은방울역입니다.")
    clock = _add_document(store, tmp_path, name="time.pdf", text="세 시에 모입니다.", process="chrome.exe")
    policy = PrivacyPolicy()
    generator = Mock()

    def generate(query, evidence):
        """입력 선정 뒤에 사용자가 삭제하거나 정책·원본을 바꾸는 시점을 재현한다."""
        assert {row.id for row in evidence} == {f"chunk-{place}", f"chunk-{clock}"}
        if change == "delete":
            store.delete_activity_record(1)
        elif change == "block":
            policy.blocked_applications.add("code.exe")
        elif change == "replace":
            with store._connect() as db:
                db.execute("UPDATE search_chunks SET text='장소 변경' WHERE id=?", (f"chunk-{place}",))
        else:
            with store._connect() as db:
                db.execute("UPDATE search_sources SET context_id=2 WHERE document_id=?", (place,))
        refs = {"none": [], "both": [f"chunk-{place}", f"chunk-{clock}"], "time_only": [f"chunk-{clock}"]}
        return RAGAnswer("은방울역에서 세 시에 모입니다.", refs[citation])

    generator.generate.side_effect = generate
    response = _client(store, policy=policy, generator=generator).post(
        "/records/answer", json={"query": "집결지와 시간은?"}
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["insufficient_evidence"] and data["evidence"] == []
    assert "변경" in data["answer"] and "은방울역" not in data["answer"]

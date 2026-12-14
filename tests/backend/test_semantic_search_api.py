"""Integration tests for Phase 12 semantic and hybrid search."""

from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.app import create_app
from backend.privacy import PrivacyPolicy
from backend.rag_service import RAGService
from shared.activity import ActiveWindow
from shared.browser import BrowserPage, UrlBlockRule
from shared.document import LocalDocument
from shared.rag import RAGAnswer, RAGRequest
from shared.search_data import DocumentChunk, SourceMetadata

MODEL_NAME = "intfloat/multilingual-e5-small"


class FakeEmbeddingService:
    """Deterministic query embedding without downloading the E5 model."""

    model_name = MODEL_NAME

    def __init__(self, vector: list[float] | None = None):
        self.vector = vector or [1.0] + [0.0] * 383
        self.queries: list[str] = []

    def embed_query(self, text: str, privacy_policy=None) -> list[float]:
        self.queries.append(text)
        if privacy_policy is not None and privacy_policy.contains_sensitive_data(text):
            raise ValueError("query contains sensitive information")
        return self.vector


def _activity(store: ActivityStore, *, title: str, process: str, ended_at: str) -> int:
    return store.save_record(
        window=ActiveWindow(
            application="Visual Studio Code" if process == "Code.exe" else "Google Chrome",
            process_name=process,
            process_id=1234,
            window_title=title,
        ),
        started_at="2026-11-10T09:00:00+00:00",
        ended_at=ended_at,
        active_duration_ms=60_000,
    )


def _add_document(
    store: ActivityStore,
    tmp_path,
    *,
    name: str,
    text: str,
    vector: list[float],
    ended_at: str = "2026-11-10T10:00:00+00:00",
    process: str = "Code.exe",
) -> int:
    context_id = _activity(
        store,
        title=f"Opened {name}",
        process=process,
        ended_at=ended_at,
    )
    path = tmp_path / name
    document_id = store.save_document_record(
        file_path=path,
        extracted_text=text,
        captured_at=ended_at,
        context_id=context_id,
    )
    metadata = SourceMetadata(
        kind="document",
        application="Visual Studio Code" if process == "Code.exe" else "Google Chrome",
        process_name=process,
        window_title=f"Opened {name}",
        started_at="2026-11-10T09:00:00+00:00",
        last_active_at=ended_at,
        captured_at=ended_at,
        content_truncated=False,
        document=LocalDocument(file_path=str(path.resolve()), file_type=path.suffix.lstrip(".")),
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
        embeddings=[vector],
    )
    return context_id


def _add_web(
    store: ActivityStore,
    *,
    text: str,
    vector: list[float],
    captured_at: str = "2026-11-10T11:00:00+00:00",
    url: str = "https://example.com/research",
) -> int:
    context_id = _activity(
        store,
        title="Browser research",
        process="chrome.exe",
        ended_at=captured_at,
    )
    browser_source_id = store.save_browser_source_record(
        browser="chrome",
        url=url,
        page_title="Research article",
        captured_at=captured_at,
    )
    metadata = SourceMetadata(
        kind="web",
        application="Google Chrome",
        process_name="chrome.exe",
        window_title="Research article - Chrome",
        started_at=captured_at,
        last_active_at=captured_at,
        captured_at=captured_at,
        content_truncated=False,
        browser=BrowserPage(
            browser="chrome",
            page_title="Research article",
            url=url,
        ),
    )
    chunk = DocumentChunk(
        id=f"web-chunk-{browser_source_id}",
        context_id=str(context_id),
        chunk_index=0,
        text=text,
        source=metadata,
    )
    store.save_search_source_from_models(
        context_id=context_id,
        source_metadata=metadata,
        chunks=[chunk],
        browser_source_id=browser_source_id,
        embeddings=[vector],
    )
    return browser_source_id


def _client(store: ActivityStore, embedding, policy: PrivacyPolicy | None = None):
    return TestClient(
        create_app(
            activity_store=store,
            browser_token="test-browser-token",
            privacy_policy=policy,
            embedding_service=embedding,
        )
    )


def test_semantic_search_ranks_by_similarity_and_restores_document_path(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    best_vector = [1.0] + [0.0] * 383
    weaker_vector = [0.8, 0.6] + [0.0] * 382
    _add_document(
        store,
        tmp_path,
        name="best.pdf",
        text="A detailed explanation of database indexing and query planning.",
        vector=best_vector,
    )
    _add_document(
        store,
        tmp_path,
        name="weaker.docx",
        text="A general note about application development.",
        vector=weaker_vector,
    )
    embedding = FakeEmbeddingService()

    response = _client(store, embedding).post(
        "/records/semantic-search",
        json={"query": "how database queries are optimized"},
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert len(data["hits"]) == 2
    assert data["hits"][0]["chunk_id"] == "chunk-1"
    assert data["hits"][0]["similarity"] > data["hits"][1]["similarity"]
    assert data["hits"][0]["record"]["document"]["file_path"].endswith("best.pdf")
    assert "database indexing" in data["hits"][0]["preview"]
    assert embedding.queries == ["how database queries are optimized"]


def test_semantic_search_combines_process_time_and_source_filters(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    vector = [1.0] + [0.0] * 383
    _add_document(
        store,
        tmp_path,
        name="matching.pdf",
        text="Machine learning search notes",
        vector=vector,
        ended_at="2026-11-10T10:00:00+00:00",
        process="Code.exe",
    )
    _add_web(
        store,
        text="Machine learning article",
        vector=vector,
        captured_at="2026-11-10T12:00:00+00:00",
    )

    response = _client(store, FakeEmbeddingService()).post(
        "/records/semantic-search",
        json={
            "query": "find my machine learning research",
            "process_name": "CODE.EXE",
            "source_type": "pdf",
            "active_from": "2026-11-10T09:30:00+00:00",
            "active_before": "2026-11-10T10:30:00+00:00",
        },
    )

    assert response.status_code == 200
    hits = response.json()["data"]["hits"]
    assert len(hits) == 1
    assert hits[0]["record"]["document"]["file_type"] == "pdf"


def test_semantic_search_returns_web_url_for_web_source(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _add_web(
        store,
        text="Research on vector databases and semantic retrieval",
        vector=[1.0] + [0.0] * 383,
    )

    response = _client(store, FakeEmbeddingService()).post(
        "/records/semantic-search",
        json={"query": "vector database research", "source_type": "web"},
    )

    assert response.status_code == 200
    hit = response.json()["data"]["hits"][0]
    assert hit["record"]["id"] == "web-1"
    assert hit["context_id"] == "1"
    assert hit["record"]["browser"]["url"] == "https://example.com/research"


def test_rag_prefers_close_hits_with_terms_beyond_preview(tmp_path):
    """일반 검색의 순위는 보존하고 AI 질의는 첫 20개 밖의 질문 조건까지 비교한다."""
    store = ActivityStore(tmp_path / "answer.db")
    embedding = FakeEmbeddingService()
    for i in range(20):
        _add_web(store, text=f"관련 없는 짧은 문구 {i}", vector=embedding.vector)
    text = "공통 안내 " * 105 + "개인용 핫스팟을 꺼야 합니다."
    target = _add_web(store, text=text, vector=[0.985, (1 - 0.985**2)**0.5] + [0.0] * 382)
    # 한 단어의 반복으로 유사도 차이가 큰 문서가 역전되지 않아야 한다.
    _add_web(store, text="개인용 핫스팟 " * 20, vector=[0.8, 0.6] + [0.0] * 382)
    hits, more = store.search_semantic_chunks(embedding.vector)
    assert more and all(hit["similarity"] == 1.0 for hit in hits)

    class CiteTop:
        """모델에 전달된 첫 조각을 그대로 인용한다."""

        def generate(self, query, evidence):
            return RAGAnswer("조건 확인", [evidence[0].id])

    service = RAGService(store, embedding, CiteTop(), PrivacyPolicy())
    result = service.answer(RAGRequest("개인용 핫스팟도 켜도 되나요?", limit=1))
    assert result.evidence[0].id == f"web-chunk-{target}"
    assert abs(result.evidence[0].similarity - 0.985) < 1e-6


def test_rag_deduplicates_before_cutoff_without_losing_distinct_sources_or_visits(tmp_path):
    """재방문이 상위 20건을 채워도 AI는 다른 출처와 미리보기 뒤에서 달라진 본문을 찾는다."""
    store = ActivityStore(tmp_path / "dedup.db")
    embedding = FakeEmbeddingService()
    prefix = "공통 안내 " * 105
    original = prefix + "원래 내용"
    for i in range(20):
        _add_web(store, text=original if i % 2 == 0 else prefix + "원래   내용",
                 vector=embedding.vector, captured_at=f"2026-11-10T11:00:{i:02}+00:00")
    lower = [0.8, 0.6] + [0.0] * 382
    # 같은 주소에서 바뀐 본문과 대소문자가 다른 URL의 원본은 모두 별개다.
    updated = _add_web(store, text=prefix + "변경된 내용", vector=lower)
    other = _add_web(store, text=original, vector=lower, url="https://example.com/Research")
    hits, more = store.search_semantic_chunks(embedding.vector)
    assert more and len({hit["context_id"] for hit in hits}) == 20
    assert all(hit["similarity"] == 1.0 for hit in hits)

    class CiteAll:
        """실제 로컬 모델에 접속하지 않고 전달받은 각 근거를 그대로 인용한다."""

        def generate(self, query, evidence):
            return RAGAnswer("내용 확인", [item.id for item in evidence])

    service = RAGService(store, embedding, CiteAll(), PrivacyPolicy())
    result = service.answer(RAGRequest("공통 안내"))
    assert [item.id for item in result.evidence] == [
        "web-chunk-1", f"web-chunk-{updated}", f"web-chunk-{other}",
    ]
    assert result.evidence[1].text.endswith("변경된 내용")


def test_semantic_search_excludes_urls_blocked_after_capture(tmp_path):
    """이미 색인된 웹 본문도 URL 규칙 적용 후 의미 검색과 RAG 후보에서 제외한다."""
    store = ActivityStore(tmp_path / "blocked-web.db")
    _add_web(
        store,
        text="A relevant article that was captured before the URL was blocked",
        vector=[1.0] + [0.0] * 383,
    )
    policy = PrivacyPolicy(blocked_urls=[UrlBlockRule("domain", "example.com")])

    response = _client(store, FakeEmbeddingService(), policy).post(
        "/records/semantic-search",
        json={"query": "relevant article", "source_type": "web"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["hits"] == []


def test_semantic_search_excludes_unrelated_similarity(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(
        store,
        tmp_path,
        name="unrelated.pdf",
        text="An unrelated document",
        vector=[0.0, 1.0] + [0.0] * 382,
    )

    response = _client(store, FakeEmbeddingService()).post(
        "/records/semantic-search",
        json={"query": "something completely different"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["hits"] == []
    assert response.json()["data"]["has_more"] is False


def test_semantic_search_excludes_blocked_applications(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _add_document(
        store,
        tmp_path,
        name="private.pdf",
        text="Private but otherwise relevant content",
        vector=[1.0] + [0.0] * 383,
    )
    policy = PrivacyPolicy(blocked_applications={"visual studio code"})

    response = _client(store, FakeEmbeddingService(), policy).post(
        "/records/semantic-search",
        json={"query": "relevant content"},
    )

    assert response.status_code == 200
    assert response.json()["data"]["hits"] == []


def test_semantic_search_rejects_invalid_query_and_time_range(tmp_path):
    client = _client(
        ActivityStore(tmp_path / "activity.db"),
        FakeEmbeddingService(),
    )
    empty = client.post("/records/semantic-search", json={"query": "   "})
    invalid_range = client.post(
        "/records/semantic-search",
        json={
            "query": "valid query",
            "active_from": "2026-11-11T10:00:00+00:00",
            "active_before": "2026-11-10T10:00:00+00:00",
        },
    )
    naive = client.post(
        "/records/semantic-search",
        json={"query": "valid query", "active_from": "2026-11-10T10:00:00"},
    )

    assert empty.status_code == 422
    assert invalid_range.status_code == 422
    assert naive.status_code == 422

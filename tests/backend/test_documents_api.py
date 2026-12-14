
"""Tests for document upload and listing endpoints."""

import os
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from fastapi.testclient import TestClient

import backend.app as app_module
from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from backend.document_extractor import MAX_DOCUMENT_SIZE
from shared.activity import ActiveWindow


class FakeEmbeddingService:
    """Deterministic embedding service for API tests."""

    model_name = "test-embedding-model"

    def embed_query(self, query, privacy_policy=None):
        return [0.1] * 384

    def split_passage(
        self,
        text: str,
        privacy_policy=None,
    ) -> list[str]:
        return [text]

    def embed_passages(
        self,
        texts: list[str],
        privacy_policy=None,
    ) -> list[list[float]]:
        return [
            [0.1] * 384
            for _ in texts
        ]


def create_docx(content: str) -> bytes:
    """Create an in-memory DOCX document for testing."""
    buffer = BytesIO()
    document = Document()

    if content:
        document.add_paragraph(content)

    document.save(buffer)
    return buffer.getvalue()


def create_pdf(content: str) -> bytes:
    """Create a minimal text PDF for testing."""
    stream = (
        f"BT /F1 12 Tf 72 720 Td ({content}) Tj ET"
    ).encode("ascii")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R "
            b"/MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 5 0 R >> >> "
            b"/Contents 4 0 R >>"
        ),
        (
            f"<< /Length {len(stream)} >>\n".encode()
            + b"stream\n"
            + stream
            + b"\nendstream"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]

    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]

    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode())
        pdf.extend(obj)
        pdf.extend(b"\nendobj\n")

    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode())
    pdf.extend(b"0000000000 65535 f \n")

    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())

    pdf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_offset}\n%%EOF\n"
        ).encode()
    )

    return bytes(pdf)


def create_client(tmp_path):
    """Create a test client with an isolated database and activity record."""
    store = ActivityStore(tmp_path / "activity.db")

    window = ActiveWindow(
        application="Visual Studio Code",
        process_name="Code.exe",
        process_id=1234,
        window_title="test.py - ContextTrace",
    )

    context_id = store.save_record(
        window=window,
        started_at="2026-10-16T10:00:00+00:00",
        ended_at="2026-10-16T10:05:00+00:00",
        active_duration_ms=300000,
    )

    client = TestClient(
        create_app(
            activity_store=store,
            document_storage_dir=tmp_path / "documents",
            embedding_service=FakeEmbeddingService(),
        )
    )

    client.context_id = str(context_id)

    return client


def test_upload_docx_success(tmp_path):
    client = create_client(tmp_path)
    content = create_docx("강써치 document upload test")

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={
            "file": (
                "test_document.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 201

    body = response.json()
    assert body["ok"] is True
    assert body["error"] is None
    assert body["data"]["file_name"] == "test_document.docx"
    assert body["data"]["file_type"] == ".docx"
    assert "강써치 document upload test" in body["data"]["extracted_text"]

    documents = client.app.state.activity_store.get_recent_document_records()
    assert len(documents) == 1

    saved_document = documents[0]

    assert saved_document.file_name == "test_document.docx"
    assert saved_document.file_type == ".docx"
    assert Path(saved_document.file_path).is_absolute()
    assert Path(saved_document.file_path).is_file()
    assert Path(saved_document.file_path).read_bytes() == content

    # 업로드 응답에 검색 소스 ID가 포함되어야 한다.
    search_source_id = body["data"]["search_source_id"]
    assert search_source_id is not None

    # 검색 청크가 DB에 저장되었는지 확인한다.
    search_chunks = (
        client.app.state.activity_store.get_search_chunks(
            search_source_id
        )
    )

    assert len(search_chunks) >= 1
    assert any(
        "강써치 document upload test" in chunk["text"]
        for chunk in search_chunks
    )

    # 각 검색 청크에 임베딩이 연결되었는지 확인한다.
    for chunk in search_chunks:
        embedding = (
            client.app.state.activity_store.get_semantic_embedding(
                chunk["id"]
            )
        )

        assert embedding is not None
        assert embedding["model_name"] == "test-embedding-model"
        assert embedding["dimension"] == 384
        assert len(embedding["vector"]) == 384


def test_upload_unsupported_extension(tmp_path):
    client = create_client(tmp_path)

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={"file": ("notes.txt", b"plain text", "text/plain")},
    )

    assert response.status_code == 415


def test_upload_docx_without_extractable_text(tmp_path):
    client = create_client(tmp_path)
    content = create_docx("")

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={
            "file": (
                "empty.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 422


def test_list_documents_after_upload(tmp_path):
    client = create_client(tmp_path)
    content = create_docx("Document stored for listing")

    upload_response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={
            "file": (
                "stored.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert upload_response.status_code == 201

    response = client.get("/documents")

    assert response.status_code == 200

    body = response.json()
    assert body["ok"] is True
    assert body["error"] is None
    assert len(body["data"]["documents"]) == 1
    assert body["data"]["documents"][0]["file_name"] == "stored.docx"
    assert (
        "Document stored for listing"
        in body["data"]["documents"][0]["extracted_text"]
    )


def test_list_documents_empty_database(tmp_path):
    client = create_client(tmp_path)

    response = client.get("/documents")

    assert response.status_code == 200
    assert response.json()["data"]["documents"] == []


def test_list_documents_rejects_invalid_limit(tmp_path):
    client = create_client(tmp_path)

    response = client.get("/documents?limit=0")

    assert response.status_code == 422


def test_upload_pdf_success(tmp_path):
    client = create_client(tmp_path)
    content = create_pdf("GangSearch PDF upload test")

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={"file": ("test_document.pdf", content, "application/pdf")},
    )

    assert response.status_code == 201

    body = response.json()
    assert body["ok"] is True
    assert body["data"]["file_name"] == "test_document.pdf"
    assert body["data"]["file_type"] == ".pdf"
    assert "GangSearch PDF upload test" in body["data"]["extracted_text"]
    assert body["data"]["search_source_id"] is not None


def test_upload_document_exceeding_size_limit(tmp_path):
    client = create_client(tmp_path)
    content = b"x" * (MAX_DOCUMENT_SIZE + 1)

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={"file": ("large.docx", content, "application/octet-stream")},
    )

    assert response.status_code == 413


def test_upload_corrupted_docx(tmp_path):
    client = create_client(tmp_path)

    response = client.post(
        "/documents",
        files={
            "file": (
                "corrupted.docx",
                b"not a valid DOCX",
                "application/octet-stream",
            )
        },
    )

    assert response.status_code == 422


def test_upload_corrupted_docx_cleans_up_temporary_file(
    tmp_path,
    monkeypatch,
):
    client = create_client(tmp_path)
    created_paths = []
    original_named_temporary_file = (
        app_module.tempfile.NamedTemporaryFile
    )

    def tracking_named_temporary_file(*args, **kwargs):
        temporary_file = original_named_temporary_file(*args, **kwargs)
        created_paths.append(Path(temporary_file.name))
        return temporary_file

    monkeypatch.setattr(
        app_module.tempfile,
        "NamedTemporaryFile",
        tracking_named_temporary_file,
    )

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={
            "file": (
                "corrupted.docx",
                b"invalid DOCX",
                "application/octet-stream",
            )
        },
    )

    assert response.status_code == 422
    assert len(created_paths) == 1
    assert not created_paths[0].exists()


def test_legacy_upload_without_context_stays_unlinked(tmp_path):
    """기존 연결 없는 업로드를 보존하고 임의 작업 ID나 검색 근거를 생성하지 않는다."""
    client = create_client(tmp_path)
    content = create_docx("Context ID is required")

    response = client.post(
        "/documents",
        files={
            "file": (
                "test.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 201
    assert response.json()["data"]["activity_record_id"] is None
    assert response.json()["data"]["search_source_id"] is None


def test_upload_document_rejects_invalid_context_id(tmp_path):
    """Document upload rejects a non-integer context ID."""
    client = create_client(tmp_path)
    content = create_docx("Invalid context ID")

    response = client.post(
        "/documents",
        data={"context_id": "invalid"},
        files={
            "file": (
                "test.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 422


def test_upload_document_rejects_missing_activity_record(tmp_path):
    """Document upload rejects a context ID that does not exist."""
    client = create_client(tmp_path)
    content = create_docx("Missing activity record")

    response = client.post(
        "/documents",
        data={"context_id": "999999"},
        files={
            "file": (
                "test.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 404


def test_upload_document_accepts_existing_activity_record(tmp_path):
    """Document upload accepts an existing activity record."""
    client = create_client(tmp_path)
    content = create_docx("Existing activity record")

    response = client.post(
        "/documents",
        data={"context_id": client.context_id},
        files={
            "file": (
                "test.docx",
                content,
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document",
            )
        },
    )

    assert response.status_code == 201
    assert response.json()["ok"] is True
    assert response.json()["data"]["search_source_id"] is not None


def observe_file(tmp_path, path, *, manual=False):
    """창 전환·시계만 대체해 실제 파일 재추출과 SQLite 색인을 확인한다."""
    state = SimpleNamespace(handle=2, tick=0)
    detector = SimpleNamespace(
        get_active_window_handle=lambda: state.handle, get_process_id=lambda _: 33,
        get_process_name=lambda _: "winword.exe" if path.suffix == ".docx" else "AcroRd32.exe",
        normalize_app_name=lambda name: name, get_window_title=lambda _: path.name,
        get_original_path=lambda *_: None if manual else str(path),
    )
    store = ActivityStore(tmp_path / "activity.db")
    tracker = ActivityTracker(detector=detector, clock=lambda: state.tick, store=store)
    client = TestClient(create_app(
        activity_tracker=tracker, activity_store=store, collection_interval=None,
        clipboard_reader=lambda: None, document_storage_dir=tmp_path / "copies",
        embedding_service=FakeEmbeddingService(),
    ))
    return client, state, store


def semantic_hits(client):
    """조회 전에 진행 중인 파일 추출을 마치고 새 검색 색인까지 검사한다."""
    response = client.post("/records/semantic-search", json={"query": "meeting"})
    assert response.status_code == 200, response.text
    return [hit["preview"] for hit in response.json()["data"]["hits"]]


@pytest.mark.parametrize("case", ["blank_pdf", "blank_docx", "corrupt", "sensitive", "missing", "race"])
def test_failed_document_refresh_clears_stale_evidence(tmp_path, monkeypatch, case):
    """최신 추출 실패 뒤에도 경로와 성공 시각은 유지하고 과거 본문·근거·벡터는 지운다."""
    path = tmp_path / ("memo.pdf" if case == "blank_pdf" else "memo.docx")
    create = create_pdf if path.suffix == ".pdf" else create_docx
    path.write_bytes(create("original meeting"))
    client, state, store = observe_file(tmp_path, path)
    with client:
        client.get("/activity/current")
        state.tick = 2
        record_id = int(client.get("/activity/current").json()["data"]["record_id"])
        assert semantic_hits(client) == ["original meeting"]
        captured_at = store.get_record_document(record_id).captured_at
        if case == "missing":
            path.unlink()
        elif case == "corrupt":
            path.write_bytes(b"broken")
        elif case == "race":
            extract = app_module.extract_observed_document

            def changing_file(filename, version):
                text = extract(filename, version)
                path.write_bytes(b"broken after parsing")
                return text

            monkeypatch.setattr(app_module, "extract_observed_document", changing_file)
        else:
            path.write_bytes(create("test@example.test" if case == "sensitive" else ""))
        state.handle, state.tick = 0, 4
        client.get("/activity/current")
        assert semantic_hits(client) == []
        data = client.get("/records/document-content", params={"record_id": record_id}).json()["data"]
        assert data["content"] is None and data["document_refresh_failed"] is True
        assert data["document_last_success_at"] == captured_at
        materials = client.get(f"/records/{record_id}/materials").json()["data"]
        assert materials["document_refresh_failed"] is True
        assert materials["original_file_path"] == str(path)
    reopened = ActivityStore(tmp_path / "activity.db")
    assert reopened.get_record_document(record_id) is None
    assert reopened.document_refresh_status(record_id)["document_last_success_at"] == captured_at
    connection = reopened._connect()
    try:
        for table in ("search_sources", "search_chunks", "semantic_embeddings"):
            assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    finally:
        connection.close()


@pytest.mark.skipif(os.name != "nt", reason="수동 원본 경로는 Windows 절대 경로만 허용한다.")
def test_manual_original_refresh_and_recovery(tmp_path):
    """창 감지가 경로를 못 줘도 직접 연결한 문서를 다시 읽고 늦은 이전 추출을 무시한다."""
    path = tmp_path / "manual.docx"
    path.write_bytes(create_docx("old meeting"))
    client, state, store = observe_file(tmp_path, path, manual=True)
    with client:
        client.get("/activity/current")
        state.tick = 2
        record_id = int(client.get("/activity/current").json()["data"]["record_id"])
        data = {"context_id": str(record_id), "original_file_path": str(path), "replace_original": "true"}

        def attach():
            return client.post("/documents", headers={"X-ContextTrace-Client": "desktop"},
                               data=data, files={"file": (path.name, path.read_bytes())})

        assert attach().status_code == 201
        assert semantic_hits(client) == ["old meeting"]
        path.write_bytes(create_docx("new meeting"))
        state.handle, state.tick = 0, 4
        client.get("/activity/current")
        assert semantic_hits(client) == ["new meeting"]
        revision = store.capture_revision(record_id, str(path))
        data["previous"] = str(path)
        other = tmp_path / "different.docx"
        response = client.post("/documents", headers={"X-ContextTrace-Client": "desktop"},
                               data={**data, "original_file_path": str(other)},
                               files={"file": (other.name, create_docx(""))})
        assert response.status_code == 422
        assert semantic_hits(client) == ["new meeting"]
        assert not store.document_refresh_status(record_id)
        path.write_bytes(create_docx(""))
        assert attach().status_code == 422
        last_success = store.document_refresh_status(record_id)["document_last_success_at"]
        assert last_success and attach().status_code == 422
        assert store.document_refresh_status(record_id)["document_last_success_at"] == last_success
        store.refresh_document(record_id, str(path), revision, "stale meeting", "2026-12-01T00:00:00Z")
        assert not semantic_hits(client)
        assert store.document_refresh_status(record_id)["document_refresh_failed"] is True
        path.write_bytes(create_docx("restored meeting"))
        assert attach().status_code == 201
        assert semantic_hits(client) == ["restored meeting"]
        assert not store.document_refresh_status(record_id)

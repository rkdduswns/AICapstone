"""실제 Qt→Uvicorn→SQLite→검색/RAG→로컬 모델 HTTP 경계를 연결해 검증한다."""

import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from docx import Document
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from backend.ollama_answer_generator import OllamaAnswerGenerator
from client.application_window import ApplicationWindow
from shared.activity import ActiveWindow


def wait_for(app, predicate, timeout=8):
    """Qt 이벤트와 실제 네트워크 콜백을 처리하면서 최종 상태를 기다린다."""
    deadline = time.monotonic() + timeout
    while not predicate():
        app.processEvents()
        assert time.monotonic() < deadline, "실제 API 응답 대기 시간 초과"
        time.sleep(0.005)
    app.processEvents()


class TestEmbeddings:
    """모델 추론 출력만 주입한다. 청크·벡터 저장·필터·유사도·근거 선택은 실제 구현이다."""

    __test__ = False
    model_name = "intfloat/multilingual-e5-small"

    def split_passage(self, text, privacy_policy=None):
        return [text]

    def embed_passages(self, texts, privacy_policy=None):
        return [[1.0] + [0.0]*383 for _ in texts]

    def embed_query(self, query, privacy_policy=None):
        return ([0.0, 1.0]+[0.0]*382) if "없는 주제" in query else [1.0]+[0.0]*383


@pytest.fixture
def runtime(tmp_path, tab_settings):
    """OS 감지와 모델의 추론 출력만 가상화하고 나머지 서버 경계를 실제 실행한다."""
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    state = SimpleNamespace(fail=False, requests=[], entered=threading.Event(), release=threading.Event())
    state.model_checks = []
    state.release.set()

    class ModelHandler(BaseHTTPRequestHandler):
        """Ollama 전송 형식을 실제 로컬 HTTP로 받고 테스트용 추론 결과만 응답한다."""

        def do_GET(self):
            """수동 상태 점검이 질문 생성과 구분되는 모델 목록 조회인지 확인한다."""
            state.model_checks.append(self.path)
            if self.path != "/api/tags":
                self.send_error(404)
                return
            content = b'{"models":[{"name":"sample:latest"}]}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append(body)
            state.entered.set()
            state.release.wait(timeout=8)
            if state.fail:
                self.send_error(503)
                return
            prompt = json.loads(body["messages"][1]["content"])
            identifier = prompt["evidence"][0]["id"]
            result = {"message": {"content": json.dumps({
                "answer": "[1]에 따르면 저장된 자료에서 검색과 출처를 확인할 수 있습니다.",
                "evidence_ids": [identifier],
            }, ensure_ascii=False)}}
            content = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, *_args):
            """프롬프트 원문을 테스트 실행 로그에 남기지 않는다."""

    model_server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    model_thread = threading.Thread(target=model_server.serve_forever, daemon=True)
    model_thread.start()
    store = ActivityStore(tmp_path / "live.db")
    record_id = store.save_record(ActiveWindow("Word", "winword.exe", 10, "검색 통합 문서"),
                                 "2026-11-20T09:00:00+00:00", "2026-11-20T09:10:00+00:00", 600000)
    tracker = ActivityTracker(store=store, detector=SimpleNamespace(get_active_window_handle=lambda: None))
    backend = create_app(activity_store=store, activity_tracker=tracker, collection_interval=None,
                         document_storage_dir=tmp_path / "copies", embedding_service=TestEmbeddings(), browser_token="live-token",
                         answer_generator=OllamaAnswerGenerator(
                             base_url=f"http://127.0.0.1:{model_server.server_port}", model="sample"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(backend, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic()+5
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline
            time.sleep(0.01)
        window = ApplicationWindow(port)
        window.show()
        window.management.check()
        try:
            wait_for(app, lambda: window.management.recent.connected)
            yield app, window, store, record_id, port, state
        finally:
            state.release.set()
            window.close()
            app.processEvents()
            server.should_exit = True
            thread.join(timeout=10)
            model_server.shutdown()
            model_server.server_close()
            model_thread.join(timeout=5)
            assert not thread.is_alive()


def upload(app, window, record_id, tmp_path):
    """최근 기록의 파일 선택에서 실제 DOCX를 지정하고 같은 ID로 갱신될 때까지 기다린다."""
    recent = window.management.recent
    window.show_management(window.management.tabs.indexOf(recent))
    wait_for(app, lambda: bool(recent.records))
    index = next(i for i, row in enumerate(recent.records) if row.id == str(record_id))
    recent.table.selectRow(index)
    file = tmp_path / "통합 자료.docx"
    doc = Document()
    doc.add_paragraph("가상 검색 통합 자료입니다. 검색과 근거 출처를 확인합니다.")
    doc.save(file)
    source_path = str(file.resolve()) if sys.platform == "win32" else r"C:\검증 자료\통합 자료.docx"
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(QFileDialog, "getOpenFileName", lambda *_args: (str(file), ""))
        if sys.platform != "win32":
            # QFile은 실제 임시 파일을 읽고 로컬 경로 메타데이터만 Windows 형식으로 보낸다.
            send = recent.original.documents.upload
            patch.setattr(recent.original.documents, "upload",
                          lambda path, rid, **kwargs: send(path, rid, source_path=source_path, **kwargs))
        recent.manual_button.click()
        assert recent.attach_button.isVisible() and recent.attach_button.isEnabled()
        recent.attach_button.click()
        wait_for(app, lambda: any(row.id == str(record_id) and row.original_file_path == source_path
                                  for row in recent.records))
    window.show_search()
    return source_path


def test_model_button_checks_installed_models_on_demand(runtime):
    """탭 진입·중복 클릭으로 추가 호출하지 않고 준비된 모델과 연결 결과를 표시한다."""
    app, window, _, _, _, state = runtime
    view = window.management
    window.show_management(view.tabs.indexOf(view.current_activity_tab))
    assert state.model_checks == [] and view.model_status.text() == "확인 전"
    view.model_button.click()
    view.model_button.click()
    assert not view.model_button.isEnabled()
    wait_for(app, view.model_button.isEnabled)
    assert "sample 사용 가능" in view.model_status.text()
    assert state.model_checks == ["/api/tags"] and state.requests == []


def test_real_upload_condition_semantic_rag_and_provenance(runtime, tmp_path):
    """업로드→조건 검색→의미 검색→Ollama HTTP→답변/원본 시각을 같은 실제 ID로 확인한다."""
    app, window, store, record_id, _, state = runtime
    source_path = upload(app, window, record_id, tmp_path)
    search = window.management.search
    window.show_management(window.management.tabs.indexOf(search))
    search.keyword.setText("검색 통합")
    search.button.click()
    wait_for(app, lambda: bool(search.records))
    assert search.records[0].id == str(record_id)
    semantic = window.management.semantic
    # 같은 검색어로 본문 탭을 열었을 때만 의미 검색을 시작한다.
    assert not semantic._chunks
    search.results.setCurrentWidget(semantic)
    wait_for(app, lambda: bool(semantic._chunks))
    assert semantic._chunks[0].context_id == str(record_id)
    window.show_search()
    window.search.query.setText("저장한 자료를 설명해줘")
    window.search.submit()
    wait_for(app, lambda: window.search._result is not None)
    result = window.search._result
    assert result.status == "answer"
    assert result.full_answer.startswith("[1]")
    evidence = result.evidence[0]
    assert evidence.context_id == str(record_id)
    assert evidence.source.document.file_path == source_path
    if sys.platform == "win32":
        assert Path(source_path).is_file()
    assert evidence.source.started_at == "2026-11-20T09:00:00+00:00"
    assert evidence.source.last_active_at != evidence.source.captured_at
    assert state.requests[0]["stream"] is False
    assert store.get_search_chunk_text(evidence.id) in evidence.text


def test_no_evidence_and_model_failure_are_not_example_answers(runtime, tmp_path):
    """일치하는 본문이 없으면 이유를 표시하고, 모델 호출 실패는 별도 오류로 안내한다."""
    app, window, _, record_id, _, state = runtime
    upload(app, window, record_id, tmp_path)
    window.search.query.setText("없는 주제 찾아줘")
    window.search.submit()
    wait_for(app, lambda: window.search._result is not None)
    assert window.search._result.status == "insufficient"
    assert window.search._result.evidence == ()
    assert window.search._result.full_answer in window.search.status.text()
    assert "Ollama를 호출하지 않았습니다" in window.search.status.text()
    assert state.requests == []
    state.fail = True
    window.search.query.setText("근거가 있는 질문")
    window.search.submit()
    wait_for(app, lambda: window.search._result is not None)
    assert window.search._result.status == "error"
    assert "Ollama" in window.search.status.text()
    assert window.search.detail_text.toPlainText() == ""


def test_cancelled_model_request_does_not_block_status_or_replace_new_query(runtime, tmp_path):
    """모델 응답을 기다릴 때 상태 API가 응답하고 취소한 결과는 새 입력에 나타나지 않는다."""
    app, window, _, record_id, port, state = runtime
    upload(app, window, record_id, tmp_path)
    state.release.clear()
    window.search.query.setText("오래 기다리는 질문")
    window.search.submit()
    wait_for(app, state.entered.is_set)
    with httpx.Client(trust_env=False, timeout=1) as client:
        assert client.get(f"http://127.0.0.1:{port}/privacy").status_code == 200
    window.search.query.setText("새 질문")
    assert window.rag.reply is None
    state.release.set()
    wait_for(app, lambda: window.search._pending_id is None)
    assert window.search._result is None
    assert window.search.detail_text.toPlainText() == ""


def test_history_displays_actual_materials_and_confirms_before_delete(runtime, tmp_path, monkeypatch):
    """개별 작업의 연결 자료 조회·취소·실제 삭제 후 검색 색인/목록 정리를 UI에서 확인한다."""
    app, window, store, record_id, _, _ = runtime
    upload(app, window, record_id, tmp_path)
    # 수동 원본 교체는 색인을 다음 검색 때 생성한다. 삭제 전 실제 근거가 있는지 먼저 확인한다.
    search = window.management.search
    window.show_management(window.management.tabs.indexOf(search))
    search.keyword.setText("검색 통합")
    search.button.click()
    search.results.setCurrentWidget(search.semantic)
    wait_for(app, lambda: any(chunk.context_id == str(record_id) for chunk in search.semantic._chunks))
    history = window.management.history
    window.show_management(window.management.tabs.indexOf(history))
    wait_for(app, lambda: history.activities.count() == 1)
    history.activities.setCurrentRow(0)
    wait_for(app, lambda: "문서 · 통합 자료.docx" in history.materials.toPlainText())
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    history.delete_button.click()
    assert store.get_record(record_id) is not None
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.Yes)
    history.delete_button.click()
    wait_for(app, lambda: store.get_record(record_id) is None and history.activities.count() == 0)
    assert store.get_recent_document_records() == []
    with store._connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM search_chunks").fetchone()[0] == 0


def test_canonical_upload_separates_backend_copy_and_original(runtime, tmp_path):
    """표준 context_id 폼과 확장 원본 경로를 함께 전송해 실제 저장·삭제 경계를 확인한다."""
    _, _, _, record_id, port, _ = runtime
    file = tmp_path / "통합 자료.docx"
    doc = Document()
    doc.add_paragraph("표준 업로드 보관본 확인")
    doc.save(file)
    original = str(file.resolve()) if sys.platform == "win32" else r"C:\검증 자료\통합 자료.docx"
    # 데스크톱의 원본 교체와 별개인 기존 표준 업로드 API의 관리 복사본 계약도 보존한다.
    with file.open("rb") as stream:
        # DOCX 추출·보관·색인을 마친 응답에는 데스크톱 업로드와 같은 30초를 허용한다.
        response = httpx.post(f"http://127.0.0.1:{port}/documents", trust_env=False,
                              timeout=httpx.Timeout(5.0, read=30.0),
                              data={"context_id": str(record_id), "original_file_path": original},
                              files={"file": (file.name, stream)}, headers={"X-ContextTrace-Client": "desktop"})
    assert response.status_code == 201
    row = httpx.get(f"http://127.0.0.1:{port}/documents", trust_env=False).json()["data"]["documents"][0]
    assert row["context_id"] == record_id and row["original_file_path"] == original
    copy = Path(row["file_path"])
    assert copy.is_file() and str(copy) != original
    assert httpx.delete(f"http://127.0.0.1:{port}/records/{record_id}", trust_env=False).is_success
    assert not copy.exists() and (tmp_path / "통합 자료.docx").is_file()

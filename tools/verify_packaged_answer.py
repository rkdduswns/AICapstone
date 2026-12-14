"""새 Windows 배포본에서 만든 작업에 DOCX를 첨부하고 실제 Ollama 답변과 출처를 확인한다."""

import io
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from docx import Document


def fixture_record(client: httpx.Client) -> str:
    """테스트 창을 전경에 두고 실제 Backend 수집기가 이 창에 발급한 ID를 기다린다."""
    import win32api
    import win32gui
    import win32process
    from PySide6.QtWidgets import QApplication, QWidget

    app = QApplication([])
    title = "모래별 자료 검증용 문서 창"
    window = QWidget()
    window.setWindowTitle(title)
    window.show()
    handle = int(window.winId())
    try:
        deadline = time.monotonic() + 35
        with ThreadPoolExecutor(max_workers=1) as network:
            while time.monotonic() < deadline:
                if win32gui.GetForegroundWindow() != handle:
                    foreground = win32gui.GetForegroundWindow()
                    thread = win32api.GetCurrentThreadId()
                    other = win32process.GetWindowThreadProcessId(foreground)[0] if foreground else thread
                    joined = False
                    try:
                        if other != thread:
                            win32process.AttachThreadInput(thread, other, True)
                            joined = True
                        win32gui.BringWindowToTop(handle)
                        win32gui.SetForegroundWindow(handle)
                    except win32gui.error:
                        pass
                    finally:
                        if joined:
                            win32process.AttachThreadInput(thread, other, False)
                request = network.submit(client.get, "/activity/current", timeout=5)
                while not request.done():
                    app.processEvents()
                    time.sleep(0.025)
                data = request.result().raise_for_status().json()["data"]
                active = data.get("window") or {}
                if (active.get("window_title") == title and active.get("process_id") == os.getpid()
                        and data.get("record_id")):
                    return data["record_id"]
                app.processEvents()
                time.sleep(0.15)
        raise AssertionError("The packaged Backend did not record the synthetic foreground window.")
    finally:
        window.close()
        app.processEvents()


def main():
    """일반 문서 업로드와 질문 API만 이용하고 서버에 저장한 근거와 답변을 대조한다."""
    if (sys.platform != "win32" or os.environ.get("GITHUB_ACTIONS") != "true"
            or os.environ.get("OLLAMA_TEST_RUNNER") != "github-hosted"):
        raise RuntimeError("The packaged answer test requires a fresh GitHub-hosted Windows VM.")
    name = "모래별_현장메모.docx"
    place = "단풍고래 자료실"
    fact = f"모래별 촬영팀이 최종 확정한 집결 장소 이름은 {place}입니다."
    document = Document()
    document.add_paragraph(fact)
    raw = io.BytesIO()
    document.save(raw)
    with httpx.Client(base_url="http://127.0.0.1:8765", trust_env=False, timeout=15) as client:
        record_id = fixture_record(client)
        client.post("/documents", data={"context_id": record_id},
                    headers={"X-ContextTrace-Client": "desktop"},
                    files={"file": (name, raw.getvalue())}).raise_for_status()
        response = client.post("/records/answer", json={"query": "모래별 촬영팀이 최종 확정한 집결 장소 이름은 무엇인가요?"},
                               timeout=155).raise_for_status().json()["data"]
    assert response["insufficient_evidence"] is False, "The installed model did not return a grounded answer."
    assert "".join(place.split()) in "".join(response["answer"].split()), "The answer omitted the documented location."
    assert any(item["title"] == name and item["context_id"] == record_id and fact in item["text"]
               for item in response["evidence"]), "The generated answer did not cite the uploaded DOCX."
    print(json.dumps({"grounded_answer": True, "document_citation": True, "model": "qwen2.5:3b"}))


if __name__ == "__main__":
    main()

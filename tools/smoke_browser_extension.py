"""격리된 Chromium에서 연결 키를 등록하고 새 탭의 첫 자료를 실제 Backend까지 검증한다."""

import json
import shutil
import socket
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
import uvicorn
from playwright.sync_api import sync_playwright

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app


def verify_extension(work: Path, port: int, key_file: Path) -> str:
    """별도 프로필에 탭 권한만 미리 허용한다. 설정 화면, 탭 이벤트와 전송은 제품 확장을 사용한다."""
    extension = work / "extension"
    shutil.copytree(Path(__file__).resolve().parents[1] / "src/browser/extension", extension)
    manifest_path = extension / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # 네이티브 권한 창 승인을 재현하지 않는다. 설치 사본에 동일한 단일 권한만 부여해 동의 후 상태를 검사한다.
    assert manifest.pop("optional_permissions") == ["tabs"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    manifest["permissions"].append("tabs")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    expected = "http://gangsearch.example.test/article"
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(work / "profile"), channel="chromium", headless=False,
            args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"],
        )
        try:
            worker = (context.service_workers or [context.wait_for_event("serviceworker")])[0]
            page = context.pages[0]
            settings_url = worker.url.rsplit("/", 1)[0] + "/popup.html?setup"
            page.goto(settings_url)
            # 권한 조회와 이벤트 연결이 끝나면 팝업에 실제 권한 상태가 표시된다.
            page.get_by_role("button", name="모든 사이트 URL 자동 연결 끄기", exact=True).wait_for()
            page.locator("#key-file").set_input_files(key_file)
            page.get_by_text("연결 키를 읽었습니다. 연결 설정 저장을 눌러 주세요.", exact=True).wait_for()
            page.locator("#port").fill(str(port))
            page.locator("#save").click()
            page.get_by_text("연결 설정을 저장했습니다.").wait_for()
            # DNS와 외부 네트워크 없이 실제 HTTP(S) 탭 이동·완료 이벤트를 발생시킨다.
            page.route(expected + "*", lambda route: route.fulfill(
                content_type="text/html", body="<title>Browser test</title><article>Private body fixture</article>"))
            page.bring_to_front()
            page.goto(expected + "?tracking=synthetic")
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    records = client.get("/records/recent").raise_for_status().json()["data"]["records"]
                    for record in records:
                        if record.get("primary_material") == {"kind": "web", "value": expected}:
                            return record["id"]
                    page.wait_for_timeout(150)
            page.goto(settings_url)
            notice = page.locator("#automatic-status").inner_text()
            raise AssertionError(f"새 사이트 URL이 첫 자료로 저장되지 않았습니다. {notice}")
        finally:
            context.close()


def main() -> None:
    """OS 전경 창만 고정하고 실제 추적기·HTTP·SQLite에 두 번째 본문 권한이 없는 URL을 연결한다."""
    with TemporaryDirectory() as folder, socket.socket() as listener:
        work = Path(folder)
        store = ActivityStore(work / "smoke.db")
        detector = SimpleNamespace(
            get_active_window_handle=lambda: 1, get_process_id=lambda hwnd: 42,
            get_process_name=lambda pid: "chrome.exe", normalize_app_name=lambda name: "Google Chrome",
            get_window_title=lambda hwnd: "Browser test",
        )
        tracker = ActivityTracker(detector=detector, store=store)
        key_file = work / "browser-token"
        key = "test_only_" * 8
        key_file.write_text(key + "\n", encoding="utf-8")
        app = create_app(activity_tracker=tracker, activity_store=store, browser_token=key,
                         clipboard_reader=lambda: None, document_storage_dir=work / "documents")
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            record_id = verify_extension(work, listener.getsockname()[1], key_file)
            source = store.get_record_browser(int(record_id))
            assert source is not None and store.get_browser_content_record(source.id) is None
            print("Chromium URL saved as the first material of the active task. No page body stored.")
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    main()

"""격리된 Chromium에서 URL 전용 연결과 사이트 동의 후 저장된 본문을 작업별로 확인한다."""

import json
import shutil
import socket
import threading
import time
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
import uvicorn
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
URL_ONLY = "http://gangsearch.example.test/article"
BODY_ORIGIN = "http://body.example.test"
BODY_URL = BODY_ORIGIN + "/field-notes"
TITLE = "GangSearch synthetic browser visit"
BODY = "현장 메모의 모임 장소는 솔빛 정원입니다."


def verify_saved_pages(client, url_only_id, body_id):
    """작업별 자료 목록과 선택 본문의 주소·출처·작업을 대조한다."""
    assert url_only_id != body_id
    source_ids = []
    for record_id, url in ((url_only_id, URL_ONLY), (body_id, BODY_URL)):
        materials = client.get(f"/records/{record_id}/materials").raise_for_status().json()["data"]
        assert materials["primary_material"] == {"kind": "web", "value": url}
        [source] = materials["web_pages"]
        assert str(source["context_id"]) == record_id and source["url"] == url
        assert source["has_content"] is (url == BODY_URL)
        source_id = source["id"]
        source_ids.append(source_id)
        params = {"record_id": record_id, "source_id": source_id}
        data = client.get("/records/web-content", params=params).raise_for_status().json()["data"]
        assert data["record_id"] == record_id and data["source_id"] == source_id
        if url == BODY_URL:
            assert data["content"]["text"] == BODY and data["content"]["page"]["url"] == url
        else:
            assert data["content"] is None
    assert source_ids[0] != source_ids[1]
    wrong_source = {"record_id": url_only_id, "source_id": source_ids[1]}
    assert client.get("/records/web-content", params=wrong_source).status_code == 404


def wait_for_record(client, page, worker, url, responses):
    """주소 정제, 현재 작업 ID, 실제 창 제목, 첫 자료가 일치하는 순간을 확인한다."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        records = client.get("/records/recent").raise_for_status().json()["data"]["records"]
        for record in records:
            if record.get("primary_material") == {"kind": "web", "value": url}:
                current = client.get("/activity/current").raise_for_status().json()["data"]
                assert current["record_id"] == record["id"] and TITLE in record["window_title"]
                return record["id"]
        page.wait_for_timeout(100)
    notice = worker.evaluate("chrome.storage.session.get('automaticNotice')")
    current = client.get("/activity/current").raise_for_status().json()["data"]
    window = current.get("window") or {}
    raise AssertionError(f"시험 URL이 현재 작업에 저장되지 않았습니다. {notice}, "
                         f"record={current['record_id']}, fixture_front={TITLE in window.get('window_title', '')}, "
                         f"responses={list(responses)}")


def verify_extension(work: Path, port: int, key_file: Path, extension_source: Path, *, headless=False):
    """테스트 프로필의 네이티브 권한만 미리 부여하고 실제 팝업으로 사이트 본문 동의를 설정한다."""
    extension = work / "extension"
    shutil.copytree(extension_source, extension)
    manifest_path = extension / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # 네이티브 권한 창을 대신해 탭 정보와 합성 본문 도메인 하나만 허용한다.
    assert manifest.pop("optional_permissions") == ["tabs"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    manifest["permissions"].append("tabs")
    manifest["host_permissions"].append(BODY_ORIGIN + "/*")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(work / "profile"), channel="chromium", headless=headless,
            args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}"],
        )
        try:
            # 합성 시험 서버의 경로·응답 코드와 재시도 헤더 유무만 보관한다.
            responses = deque(maxlen=12)
            paths = {f"http://127.0.0.1:{port}/browser/{name}": name for name in ("connection", "source", "content")}

            def observe(response):
                if name := paths.get(response.url):
                    pending = bool(response.headers.get("x-contexttrace-visit-start"))
                    responses.append((name, response.status, pending))

            context.on("response", observe)
            worker = (context.service_workers or [context.wait_for_event("serviceworker")])[0]
            settings_url = worker.url.rsplit("/", 1)[0] + "/popup.html?setup"
            deadline = time.monotonic() + 15
            while not (page := next((tab for tab in context.pages if tab.url == settings_url), None)):
                assert time.monotonic() < deadline, "최초 설치 후 연결 키 설정 탭이 열리지 않았습니다."
                context.pages[0].wait_for_timeout(100)
            page.bring_to_front()
            page.get_by_role("button", name="모든 사이트 URL 자동 연결 끄기", exact=True).wait_for()
            page.locator("#port").fill(str(port))
            page.locator("#key-file").set_input_files(key_file)
            page.get_by_text("Backend 연결을 확인하고 설정을 저장했습니다.", exact=True).wait_for()
            page.route(URL_ONLY + "*", lambda route: route.fulfill(
                content_type="text/html", body=f"<title>{TITLE}</title><article>URL only fixture</article>"))
            page.route(BODY_ORIGIN + "/**", lambda route: route.fulfill(
                content_type="text/html", body=f"<meta charset=utf-8><title>{TITLE}</title><article></article>"))
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                page.bring_to_front()
                page.goto(URL_ONLY + "?tracking=synthetic")
                url_only_id = wait_for_record(client, page, worker, URL_ONLY, responses)

                page.goto(BODY_ORIGIN + "/preferences")
                # 실제 팝업과 같이 현재 탭이 시험 사이트인 상태로 설정 UI를 연다.
                with context.expect_page() as opened:
                    worker.evaluate("url => chrome.tabs.create({url, active: false})", settings_url)
                popup = opened.value
                popup.get_by_role("button", name="이 사이트 자동 연결 끄기", exact=True).click()
                popup.get_by_role("button", name="이 사이트 URL·본문 자동 연결 켜기", exact=True).click()
                popup.get_by_role("button", name="이 사이트 본문 자동 저장 끄기", exact=True).wait_for()
                popup.close()
                page.bring_to_front()
                page.goto(BODY_URL + "?tracking=synthetic")
                body_id = wait_for_record(client, page, worker, BODY_URL, responses)
                # 주소가 먼저 저장된 후에야 본문을 렌더링하는 웹 앱을 재현한다.
                page.wait_for_timeout(350)
                page.locator("article").evaluate("(node, value) => { node.textContent = value; }", BODY)
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    data = client.get(f"/records/{body_id}/materials").raise_for_status().json()["data"]
                    if any(source["has_content"] for source in data["web_pages"]):
                        break
                    page.wait_for_timeout(100)
                else:
                    notice = worker.evaluate("chrome.storage.session.get('automaticNotice')")
                    raise AssertionError(f"Rendered body was not saved for record {body_id}: {notice}, {list(responses)}")
                verify_saved_pages(client, url_only_id, body_id)
                return url_only_id, body_id
        finally:
            context.close()


def main() -> None:
    """OS 전경 창만 고정하고 실제 추적기·HTTP·SQLite로 두 방문의 자료와 본문을 검증한다."""
    from backend.activity_store import ActivityStore
    from backend.activity_tracker import ActivityTracker
    from backend.app import create_app

    with TemporaryDirectory() as folder, socket.socket() as listener:
        work = Path(folder)
        store = ActivityStore(work / "smoke.db")
        detector = SimpleNamespace(
            get_active_window_handle=lambda: 1, get_process_id=lambda hwnd: 42,
            get_process_name=lambda pid: "chrome.exe", normalize_app_name=lambda name: "Google Chrome",
            get_window_title=lambda hwnd: TITLE,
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
            verify_extension(work, listener.getsockname()[1], key_file, ROOT / "src/browser/extension", headless=True)
            print("Chromium verified separate URL-only and consented, late-rendered body visits.")
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    main()

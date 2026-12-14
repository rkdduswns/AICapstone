"""격리된 Chromium에서 URL 전용 연결과 사이트 동의 후 저장된 본문을 작업별로 확인한다."""

import json
import shutil
import socket
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
import uvicorn
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
URL_ONLY = "http://gangsearch.example.test/article"
BODY_ORIGIN = "https://www.gameple.co.kr"
PROVISIONAL_URL = BODY_ORIGIN + "/loading.html"
BODY_URL = BODY_ORIGIN + "/news/articleView.html?idxno=123456"
TITLE = "GangSearch synthetic browser visit"
AWAY_TITLE = "GangSearch separate test application"
BODY = "현장 메모의 모임 장소는 솔빛 정원입니다."
UPDATED_BODY = "현장 메모의 최종 모임 장소는 달빛 도서관입니다."


def verify_saved_pages(client, url_only_id, body_id, away_id, return_id):
    """작업별 자료 목록과 선택 본문의 주소·출처·작업을 대조한다."""
    assert len({url_only_id, body_id, away_id, return_id}) == 4
    away = client.get(f"/records/{away_id}/materials").raise_for_status().json()["data"]
    assert away["web_pages"] == [] and away["primary_material"] is None
    source_ids = []
    for record_id, url in ((url_only_id, URL_ONLY), (body_id, BODY_URL), (return_id, BODY_URL)):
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
            assert data["content"]["text"] == UPDATED_BODY and data["content"]["page"]["url"] == url
            assert data["content"]["page"]["page_title"] == TITLE
        else:
            assert data["content"] is None
    assert len(set(source_ids)) == len(source_ids)
    for record_id in (url_only_id, return_id):
        wrong_source = {"record_id": record_id, "source_id": source_ids[1]}
        assert client.get("/records/web-content", params=wrong_source).status_code == 404


def wait_for_record(client, page, worker, url, responses, *, previous_id=None):
    """주소 정제, 현재 작업 ID, 실제 창 제목, 첫 자료가 일치하는 순간을 확인한다."""
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        records = client.get("/records/recent").raise_for_status().json()["data"]["records"]
        for record in records:
            if record["id"] != previous_id and record.get("primary_material") == {"kind": "web", "value": url}:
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


def wait_for_body(client, page, worker, record_id, expected, responses):
    """초기 렌더링, SPA 본문 갱신, 재방문이 각각 작업별 저장 본문에 반영될 때까지 기다린다."""
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        data = client.get("/records/web-content", params={"record_id": record_id}).raise_for_status().json()["data"]
        if data["content"] and data["content"]["text"] == expected:
            return
        page.wait_for_timeout(150)
    notice = worker.evaluate("chrome.storage.session.get('automaticNotice')")
    saved_length = len(data["content"]["text"]) if data["content"] else 0
    raise AssertionError(f"Expected rendered text was not saved for record {record_id}: "
                         f"saved_length={saved_length}, {notice}, {list(responses)}")


def prepare_extension(extension_source: Path, extension: Path, *, all_hosts=False):
    """테스트용 확장 사본에 네이티브 권한 창에서 허용할 권한만 준비한다."""
    shutil.copytree(extension_source, extension)
    manifest_path = extension / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest.pop("optional_permissions") == ["tabs"]
    assert manifest["host_permissions"] == ["http://127.0.0.1/*"]
    manifest["permissions"].append("tabs")
    grants = manifest.pop("optional_host_permissions") if all_hosts else [BODY_ORIGIN + "/*"]
    manifest["host_permissions"].extend(grants)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


def launch_profile(playwright, profile, extension, headless, *extra_args):
    # 설치 마법사가 사용자에게 표시하는 것과 똑같이 긴 정규 경로를 Chromium에 전달한다.
    extension = extension.resolve()
    return playwright.chromium.launch_persistent_context(
        str(profile), channel="chromium", headless=headless,
        args=[*extra_args, f"--disable-extensions-except={extension}", f"--load-extension={extension}",
              "--no-proxy-server", "--host-resolver-rules=MAP www.gameple.co.kr 127.0.0.1"],
    )


def initial_tab(context, worker):
    settings_url = worker.url.rsplit("/", 1)[0] + "/popup.html?setup"
    deadline = time.monotonic() + 15
    while not (page := next((tab for tab in context.pages if tab.url == settings_url), None)):
        assert time.monotonic() < deadline, "최초 설치 후 연결 키 설정 탭이 열리지 않았습니다."
        context.pages[0].wait_for_timeout(100)
    page.bring_to_front()
    return page


def verify_extension(work: Path, port: int, key_file: Path, extension_source: Path, other_task, *, headless=False):
    """기존 키 파일 연결과 사이트별 동의, 로딩 중 이동과 같은 탭의 재방문을 검증한다."""
    extension = work / "extension"
    prepare_extension(extension_source, extension)
    with sync_playwright() as playwright:
        context = launch_profile(playwright, work / "profile", extension, headless)
        try:
            # 합성 시험 서버의 경로·응답 코드와 재시도 헤더 유무만 보관한다.
            responses = deque(maxlen=12)
            paths = {f"http://127.0.0.1:{port}/browser/{name}": name
                     for name in ("connection", "visit", "source", "content")}

            def observe(response):
                if name := paths.get(response.url):
                    pending = bool(response.headers.get("x-contexttrace-visit-start"))
                    responses.append((name, response.status, pending))

            context.on("response", observe)
            worker = (context.service_workers or [context.wait_for_event("serviceworker")])[0]
            page = initial_tab(context, worker)
            settings_url = page.url
            page.get_by_role("button", name="모든 사이트 URL 자동 연결 끄기", exact=True).wait_for()
            page.locator("#port").fill(str(port))
            page.locator("#key-file").set_input_files(key_file)
            page.get_by_text("Backend 연결을 확인하고 설정을 저장했습니다.", exact=True).wait_for()
            page.route(URL_ONLY + "*", lambda route: route.fulfill(
                content_type="text/html", body=f"<title>{TITLE}</title><article>URL only fixture</article>"))
            held = []

            def fixture(route):
                if route.request.url == BODY_ORIGIN + "/slow-image":
                    held.append(route)
                    return
                if route.request.url == PROVISIONAL_URL:
                    html = "<title>Preparing synthetic workspace</title><img src='/slow-image'><article>Loading</article>"
                elif route.request.url == BODY_URL or route.request.url.startswith(BODY_URL + "&"):
                    html = f"<meta charset=utf-8><title>{TITLE}</title><article data-note='solbit'></article>"
                else:
                    html = "<title>Synthetic landing page</title><article>No article selected</article>"
                route.fulfill(content_type="text/html", body=html)

            page.route(BODY_ORIGIN + "/**", fixture)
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
                # 주소가 이미 보이지만 하위 요청이 끝나지 않은 페이지는 2초가 지나도 연결하지 않는다.
                page.goto(PROVISIONAL_URL, wait_until="domcontentloaded")
                page.wait_for_timeout(3200)
                assert held and page.evaluate("document.readyState") != "complete"
                before = client.get("/records/recent").raise_for_status().json()["data"]["records"]
                for row in before:
                    materials = client.get(f"/records/{row['id']}/materials").raise_for_status().json()["data"]
                    assert all(source["url"] != PROVISIONAL_URL for source in materials["web_pages"])
                held.pop().fulfill(status=204, body="")
                final_url = BODY_URL + "&utm_source=synthetic"
                page.evaluate("url => location.replace(url)", final_url)
                page.wait_for_url(final_url)
                body_id = wait_for_record(client, page, worker, BODY_URL, responses)
                # 주소가 먼저 저장된 후에야 본문을 렌더링하는 웹 앱을 재현한다.
                page.wait_for_timeout(350)
                page.locator("article").evaluate("(node, value) => { node.textContent = value; }", BODY)
                wait_for_body(client, page, worker, body_id, BODY, responses)
                # 같은 주소/제목의 SPA가 이미 비어 있지 않은 본문을 다시 렌더링한다.
                page.locator("article").evaluate("(node, value) => { node.textContent = value; }", UPDATED_BODY)
                wait_for_body(client, page, worker, body_id, UPDATED_BODY, responses)
                before_return = page.evaluate("performance.timeOrigin")
                with other_task(AWAY_TITLE) as pump:
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if pump:
                            pump()
                        away = client.get("/activity/current").raise_for_status().json()["data"]
                        if away["record_id"] and (away.get("window") or {}).get("window_title") == AWAY_TITLE:
                            away_id = away["record_id"]
                            break
                        page.wait_for_timeout(100)
                    else:
                        raise AssertionError("Separate synthetic application's activity was not observed")
                return_id = wait_for_record(client, page, worker, BODY_URL, responses, previous_id=body_id)
                assert page.url == final_url and page.evaluate("performance.timeOrigin") == before_return
                wait_for_body(client, page, worker, return_id, UPDATED_BODY, responses)
                visits = (url_only_id, body_id, away_id, return_id)
                verify_saved_pages(client, *visits)
                target = client.get(f"/records/{return_id}/materials").raise_for_status().json()["data"]["primary_material"]
                assert target == {"kind": "web", "value": BODY_URL}
                page.goto(target["value"])
                assert page.url == BODY_URL and page.locator("article[data-note='solbit']").count() == 1
                return visits
        finally:
            context.close()


def verify_distinct_visits(client, page, worker, desktop):
    """같은 제목·경로의 두 자료와 차단 탭을 별도 프로필에서 실제 확장으로 확인한다."""
    watch = "https://qa-pages.example.test/watch"
    blocked = "https://qa-hidden.example.test/private"
    allowed = "https://qa-pages.example.test/public"
    fixtures = {watch + "?v=red": "첫 방문의 빨강 메모입니다.",
                watch + "?v=blue": "둘째 방문의 파랑 메모입니다.",
                blocked: "기록되면 안 되는 비공개 메모입니다.",
                allowed: "차단 탭 다음의 공개 메모입니다."}
    private_title = "GangSearch restricted fixture"

    def render(route):
        """시험 주소는 네트워크에 접속하지 않고 같은 탭에서 합성 본문을 렌더링한다."""
        url = route.request.url
        title = private_title if url == blocked else TITLE
        route.fulfill(content_type="text/html", body=f"<meta charset=utf-8><title>{title}</title>"
                      f"<article>{fixtures[url]}</article>")

    for url in fixtures:
        page.route(url, render)
    previous, visited = None, {}
    for color in ("red", "blue"):
        url = watch + "?v=" + color
        page.goto(url)
        previous = wait_for_record(client, page, worker, watch, (), previous_id=previous)
        wait_for_body(client, page, worker, previous, fixtures[url], ())
        visited[previous] = fixtures[url]
    assert len(visited) == 2
    for record_id, text in visited.items():
        result = client.get("/records/web-content", params={"record_id": record_id}).raise_for_status()
        assert result.json()["data"]["content"]["text"] == text

    path = "/privacy/blocked-urls"
    rules = [{"kind": "domain", "value": "qa-hidden.example.test"}]
    client.put(path, headers=desktop, json={"blocked_urls": rules}).raise_for_status()
    try:
        page.goto(blocked)
        page.wait_for_timeout(4000)
        current = client.get("/activity/current").raise_for_status().json()["data"]
        assert current["record_id"] is None and current.get("pending_browser_id")
        page.goto(allowed)
        record_id = wait_for_record(client, page, worker, allowed, ())
        wait_for_body(client, page, worker, record_id, fixtures[allowed], ())
        recent = client.get("/records/recent").raise_for_status().text
        assert private_title not in recent and blocked not in recent
    finally:
        client.put(path, headers=desktop, json={"blocked_urls": []}).raise_for_status()


def verify_extension_manager(setup, base, extension_id):
    """별도 탭에서 미등록 확장 안내와 등록된 확장의 실제 관리 화면 전환을 확인한다."""
    original = setup.url
    tab = setup.context.new_page()
    try:
        # 다른 경로의 확장이 설치돼 있어도 안내를 가로채거나 기존 연결을 바꾸면 안 된다.
        other = "a" * 32 if extension_id != "a" * 32 else "b" * 32
        tab.goto(f"{base}/browser/setup?extension={other}&manager=chrome")
        assert tab.locator("#address").input_value() == "chrome://extensions/"
        assert tab.locator("#copy").is_visible()
        assert not tab.locator('meta[http-equiv="refresh" i]').count()

        # 주소창에 직접 입력하지 않고 통합 설정의 로컬 주소에서 시작해야 한다.
        tab.goto(f"{base}/browser/setup?extension={extension_id}&manager=chrome", wait_until="commit")
        tab.wait_for_url("chrome://extensions/", timeout=15000)
        tab.locator("extensions-manager").wait_for(state="attached", timeout=15000)
        assert not setup.is_closed() and setup.url == original
    finally:
        tab.close()
        setup.bring_to_front()


def verify_onboarding(work, port, extension_source, *, headless=False, check_manager=False):
    """새 프로필에서 설치 마법사 연결·권한 적용부터 서로 다른 사이트의 본문 수집까지 확인한다."""
    from client.onboarding import unpacked_extension_id

    extension = work / "onboarding-extension"
    prepare_extension(extension_source, extension, all_hosts=True)
    base = f"http://127.0.0.1:{port}"
    desktop = {"X-ContextTrace-Client": "desktop"}
    with sync_playwright() as playwright, httpx.Client(base_url=base, trust_env=False) as client:
        # 소스 회귀 검사만 공백이 있는 프로필을 지정해 설치본의 전경 창 추적은 그대로 유지한다.
        profile = work / "onboarding-profile"
        extra = ["--profile-directory=Profile 1"] if check_manager else []
        context = launch_profile(playwright, profile, extension, headless, *extra)
        try:
            worker = (context.service_workers or [context.wait_for_event("serviceworker")])[0]
            page = initial_tab(context, worker)
            extension_id = worker.evaluate("chrome.runtime.id")
            expected_id = unpacked_extension_id(extension.resolve())
            assert extension_id == expected_id, (
                f"Temporary extension path={extension}, resolved={extension.resolve()}, "
                f"Chrome ID={extension_id}, desktop ID={expected_id}")
            assert worker.evaluate("chrome.storage.local.get('token').then(s => !s.token)")
            client.put("/privacy/paused", headers=desktop, json={"paused": True}).raise_for_status()
            options = {"collect_urls": True, "collect_body": True, "extension_id": extension_id}
            start = client.post("/browser/setup/start", headers=desktop, json=options).raise_for_status()
            code = start.json()["data"]["code"]
            try:
                page.goto(f"{base}/browser/setup?extension={extension_id}#{code}", wait_until="commit")
                page.locator("#apply:enabled").wait_for(timeout=15000)
                assert page.url == worker.url.rsplit("/", 1)[0] + "/onboarding.html"
                assert client.get("/browser/setup/status", headers=desktop).json()["data"]["state"] == "claimed"
                page.locator("#apply").click()
                page.get_by_text("브라우저 연결을 마쳤습니다. 설치 프로그램으로 돌아가세요.", exact=True).wait_for()
            except PlaywrightError:
                # 브라우저 예외에 코드가 담긴 탐색 URL이 포함될 수 있다.
                state = client.get("/browser/setup/status", headers=desktop).json()["data"]["state"]
                raise AssertionError(f"Browser onboarding failed. Desktop status was {state}") from None
            assert client.get("/browser/setup/status", headers=desktop).json()["data"]["state"] == "complete"
            if check_manager:
                assert (profile / "Profile 1").is_dir()
                verify_extension_manager(page, base, extension_id)
                print("Chromium verified the extension manager and preserved the setup tab in Profile 1.")
            assert client.get("/privacy").json()["data"]["settings"]["paused"] is True
            client.put("/privacy/paused", headers=desktop, json={"paused": False}).raise_for_status()
            fixtures = {"https://setup-first.example.test/notes": "첫 설정 시험의 본문입니다.",
                        "https://setup-second.example.test/article": "다른 사이트의 독립된 본문입니다."}

            def render(route):
                route.fulfill(content_type="text/html", body=f"<meta charset=utf-8><title>{TITLE}</title>"
                              f"<article>{fixtures[route.request.url]}</article>")

            record_ids = []
            for url, body in fixtures.items():
                page.route(url, render)
                page.goto(url)
                record_id = wait_for_record(client, page, worker, url, ())
                wait_for_body(client, page, worker, record_id, body, ())
                record_ids.append(record_id)
            # 한 창·탭에서 같은 제목의 페이지를 번갈아 재방문해도 각 작업에 URL과 본문이 남아야 한다.
            for (url, body), previous_id in zip(fixtures.items(), tuple(record_ids)):
                page.goto(url)
                record_id = wait_for_record(client, page, worker, url, (), previous_id=previous_id)
                wait_for_body(client, page, worker, record_id, body, ())
                record_ids.append(record_id)
            assert len(set(record_ids)) == 4
            assert worker.evaluate("chrome.storage.local.get(['globalBody','bodySites','autoSites']).then("
                                   "s => s.globalBody === true && !s.bodySites?.length && !s.autoSites?.length)")
            verify_distinct_visits(client, page, worker, desktop)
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
        foreground = SimpleNamespace(process="chrome.exe", title=TITLE)

        @contextmanager
        def switch_detector(title):
            # Chromium의 탭/창 이벤트 없이 OS 작업 ID만 바뀌는 경우를 재현한다.
            foreground.process, foreground.title = "notepad.exe", title
            try:
                yield
            finally:
                foreground.process, foreground.title = "chrome.exe", TITLE

        detector = SimpleNamespace(
            get_active_window_handle=lambda: 1 if foreground.process == "chrome.exe" else 2,
            get_process_id=lambda hwnd: hwnd + 40, get_process_name=lambda pid: foreground.process,
            normalize_app_name=lambda name: name, get_window_title=lambda hwnd: foreground.title,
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
            verify_extension(work, listener.getsockname()[1], key_file, ROOT / "src/browser/extension",
                             switch_detector, headless=True)
            verify_onboarding(work, listener.getsockname()[1], ROOT / "src/browser/extension",
                              headless=True, check_manager=True)
            print("Chromium verified final URL, live DOM, application switch, return visit, and reopen target.")
        finally:
            server.should_exit = True
            thread.join(timeout=10)


if __name__ == "__main__":
    main()

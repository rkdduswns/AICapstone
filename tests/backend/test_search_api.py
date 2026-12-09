"""Integration tests for explicit metadata search."""

from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.app import create_app
from backend.privacy import PrivacyPolicy
from shared.activity import ActiveWindow
from shared.browser import UrlBlockRule


def _save_activity(store: ActivityStore, *, title: str, ended_at: str) -> int:
    return store.save_record(
        window=ActiveWindow(
            application="Visual Studio Code",
            process_name="Code.exe",
            process_id=1234,
            window_title=title,
        ),
        started_at="2026-10-15T08:00:00+00:00",
        ended_at=ended_at,
        active_duration_ms=60_000,
    )


def _client(store: ActivityStore, policy: PrivacyPolicy | None = None) -> TestClient:
    return TestClient(
        create_app(
            activity_store=store,
            browser_token="test-browser-token",
            privacy_policy=policy,
        )
    )


def _browser_activity(store: ActivityStore, hour: int = 8) -> int:
    """같은 창 제목으로도 별개 방문을 만들 수 있게 실제 작업 ID를 저장한다."""
    return store.save_record(
        window=ActiveWindow("Google Chrome", "chrome.exe", 1234, "Project - Google Chrome"),
        started_at=f"2026-10-15T{hour:02d}:00:00+00:00",
        ended_at=f"2026-10-15T{hour:02d}:08:00+00:00",
        active_duration_ms=60_000,
    )


def test_linked_browser_visit_uses_one_activity_id_across_source_filters(tmp_path):
    """검색 출처를 바꿔도 웹·문서를 연결한 방문의 ID와 실제 활성 시각을 유지한다."""
    store = ActivityStore(tmp_path / "activity.db")
    visit = _browser_activity(store)
    url = "https://example.test/project"
    store.save_browser_source_record(
        "chrome", url, "Project page", "2026-10-15T08:03:00+00:00", visit
    )
    store.save_document_record(
        tmp_path / "project.pdf", "Sample document", "2026-10-15T08:04:00+00:00", context_id=visit
    )
    client = _client(store)

    for source_type in ("all", "web", "pdf"):
        response = client.get("/records/search", params={"source_type": source_type, "limit": 1})
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["has_more"] is False
        record, = data["records"]
        assert record["id"] == str(visit)
        assert record["browser"]["url"] == url
        assert record["document"]["file_type"] == "pdf"
        assert record["started_at"] == "2026-10-15T08:00:00+00:00"
        assert record["last_active_at"] == "2026-10-15T08:08:00+00:00"
        assert record["active_duration_ms"] == 60_000


def test_search_keeps_separate_visits_and_unlinked_capture_of_same_page(tmp_path):
    """URL·제목이 같아도 실제 연결이 다른 방문과 독립 수집 자료를 구분한다."""
    store = ActivityStore(tmp_path / "activity.db")
    first = _browser_activity(store)
    second = _browser_activity(store, hour=9)
    page = ("chrome", "https://example.test/project", "Project page")
    store.save_browser_source_record(*page, "2026-10-15T08:03:00+00:00", first)
    store.save_browser_source_record(*page, "2026-10-15T09:03:00+00:00", second)
    independent = store.save_browser_source_record(*page, "2026-10-15T09:03:00+00:00")

    response = _client(store).get("/records/search", params={"keyword": "Project"})
    assert response.status_code == 200
    records = response.json()["data"]["records"]
    assert [row["id"] for row in records] == [str(second), f"web-{independent}", str(first)]
    assert all(row["browser"]["url"] == page[1] for row in records)
    assert all(row["primary_material"] == {"kind": "web", "value": page[1]} for row in records)


def test_search_finds_earlier_page_title_and_excludes_blocked_capture(tmp_path):
    """같은 작업에 저장한 이전 제목도 검색하되, 차단된 페이지는 반환하지 않는다."""
    store = ActivityStore(tmp_path / "activity.db")
    visit = _browser_activity(store)
    url = "https://example.test/project"
    store.save_browser_source_record("chrome", url, "Draft", "2026-10-15T08:01:00+00:00", visit)
    store.save_browser_source_record(
        "chrome", url, "Published", "2026-10-15T08:02:00+00:00", visit
    )
    blocked = "https://private.test/denied"
    store.save_browser_source_record(
        "chrome", blocked, "Restricted", "2026-10-15T08:03:00+00:00", visit
    )
    client = _client(store, PrivacyPolicy(blocked_urls=[UrlBlockRule("exact", blocked)]))

    for keyword, title in (("", "Published"), ("draft", "Draft")):
        response = client.get("/records/search", params={"keyword": keyword, "source_type": "web"})
        assert response.status_code == 200
        record, = response.json()["data"]["records"]
        assert record["id"] == str(visit)
        assert record["browser"]["page_title"] == title
        assert record["browser"]["url"] == url
    response = client.get("/records/search", params={"keyword": "Restricted"})
    assert response.status_code == 200
    assert response.json()["data"]["records"] == []


def test_blocking_linked_url_keeps_the_separate_document_searchable(tmp_path):
    """웹 주소를 차단해도 같은 작업에 연결한 문서는 제목으로 찾을 수 있다."""
    store = ActivityStore(tmp_path / "activity.db")
    visit = _browser_activity(store)
    url = "https://private.test/project"
    store.save_browser_source_record("chrome", url, "Blocked page", "2026-10-15T08:03:00Z", visit)
    store.save_document_record(
        tmp_path / "project.pdf", "Sample document", "2026-10-15T08:04:00Z", context_id=visit
    )
    client = _client(store, PrivacyPolicy(blocked_urls=[UrlBlockRule("exact", url)]))

    for source_type in ("all", "document"):
        records = client.get("/records/search", params={"source_type": source_type}).json()["data"]["records"]
        record, = records
        assert record["id"] == str(visit) and record["browser"] is None
        assert record["document"]["file_type"] == "pdf"
    assert client.get("/records/search", params={"source_type": "web"}).json()["data"]["records"] == []


def test_legacy_query_is_removed_before_returning_or_matching_a_blocked_url(tmp_path):
    """이전 DB에 남은 원문 쿼리는 숨기고 정제한 주소에 대한 차단도 적용한다."""
    store = ActivityStore(tmp_path / "activity.db")
    visit = _browser_activity(store)
    url = "https://example.test/report"
    store.save_browser_source_record("chrome", url + "?old=example", "Report", "2026-10-15T08:03:00Z", visit)

    record, = _client(store).get("/records/search").json()["data"]["records"]
    assert record["id"] == str(visit) and record["browser"]["url"] == url
    blocked = _client(store, PrivacyPolicy(blocked_urls=[UrlBlockRule("exact", url)]))
    assert blocked.get("/records/search").json()["data"]["records"] == []


def test_search_returns_activity_and_web_metadata(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _save_activity(
        store,
        title="Planning notes",
        ended_at="2026-10-15T08:02:00+00:00",
    )
    store.save_browser_source_record(
        browser="chrome",
        url="https://example.com/planning",
        page_title="Planning reference",
        captured_at="2026-10-15T08:03:00+00:00",
    )

    response = _client(store).get("/records/search")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["error"] is None
    assert payload["data"]["has_more"] is False
    assert {record["id"] for record in payload["data"]["records"]} == {
        "1",
        "web-1",
    }
    assert all("content" not in record for record in payload["data"]["records"])


def test_web_search_excludes_urls_blocked_after_capture(tmp_path):
    """이미 저장된 웹 기록도 URL 차단 적용 후 조건 검색 결과에 노출하지 않는다."""
    store = ActivityStore(tmp_path / "blocked-web-search.db")
    store.save_browser_source_record(
        browser="chrome", url="https://private.example.com/page", page_title="Private page",
        captured_at="2026-10-15T08:03:00+00:00",
    )
    policy = PrivacyPolicy(blocked_urls=[UrlBlockRule("domain", "example.com")])

    response = _client(store, policy).get("/records/search", params={"source_type": "web"})

    assert response.status_code == 200
    assert response.json()["data"]["records"] == []


def test_search_applies_keyword_process_and_time_as_and_filters(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _save_activity(
        store,
        title="Planning notes",
        ended_at="2026-10-15T08:02:00+00:00",
    )
    _save_activity(
        store,
        title="Planning archive",
        ended_at="2026-10-16T08:02:00+00:00",
    )

    response = _client(store).get(
        "/records/search",
        params={
            "keyword": "  PLAN  ",
            "process_name": "  CODE.EXE ",
            "active_from": "2026-10-15T08:01:00+00:00",
            "active_before": "2026-10-16T00:00:00+00:00",
            "sort": "oldest",
            "limit": 1,
        },
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["request"]["keyword"] == "PLAN"
    assert data["request"]["process_name"] == "code.exe"
    assert [record["id"] for record in data["records"]] == ["1"]
    assert data["has_more"] is False


def test_search_filters_pdf_and_docx_sources(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    pdf_context = _save_activity(
        store,
        title="PDF context",
        ended_at="2026-10-15T08:02:00+00:00",
    )
    docx_context = _save_activity(
        store,
        title="DOCX context",
        ended_at="2026-10-15T09:02:00+00:00",
    )
    store.save_document_record(
        file_path=tmp_path / "report.pdf",
        file_name="report.pdf",
        extracted_text="private PDF body",
        captured_at="2026-10-15T08:03:00+00:00",
        context_id=pdf_context,
    )
    store.save_document_record(
        file_path=tmp_path / "notes.docx",
        file_name="notes.docx",
        extracted_text="private DOCX body",
        captured_at="2026-10-15T09:03:00+00:00",
        context_id=docx_context,
    )

    client = _client(store)
    pdf_response = client.get("/records/search", params={"source_type": "pdf"})
    document_response = client.get(
        "/records/search",
        params={"source_type": "document"},
    )

    assert [item["id"] for item in pdf_response.json()["data"]["records"]] == [
        str(pdf_context)
    ]
    assert {
        item["document"]["file_type"]
        for item in document_response.json()["data"]["records"]
    } == {"pdf", "docx"}
    assert "private PDF body" not in document_response.text
    assert "private DOCX body" not in document_response.text


def test_search_reports_more_only_when_an_extra_match_exists(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    for day in (15, 16, 17):
        _save_activity(
            store,
            title="Repeated title",
            ended_at=f"2026-10-{day}T08:02:00+00:00",
        )

    response = _client(store).get("/records/search", params={"limit": 2})

    assert response.status_code == 200
    assert len(response.json()["data"]["records"]) == 2
    assert response.json()["data"]["has_more"] is True


def test_search_rejects_naive_or_reversed_time_boundaries(tmp_path):
    client = _client(ActivityStore(tmp_path / "activity.db"))

    naive = client.get(
        "/records/search",
        params={"active_from": "2026-10-15T08:00:00"},
    )
    reversed_bounds = client.get(
        "/records/search",
        params={
            "active_from": "2026-10-16T08:00:00+00:00",
            "active_before": "2026-10-15T08:00:00+00:00",
        },
    )

    assert naive.status_code == 422
    assert reversed_bounds.status_code == 422


def test_search_excludes_blocked_applications(tmp_path):
    store = ActivityStore(tmp_path / "activity.db")
    _save_activity(
        store,
        title="Private work",
        ended_at="2026-10-15T08:02:00+00:00",
    )
    policy = PrivacyPolicy(blocked_applications={"visual studio code"})

    response = _client(store, policy).get("/records/search")

    assert response.status_code == 200
    assert response.json()["data"]["records"] == []
    assert response.json()["data"]["has_more"] is False

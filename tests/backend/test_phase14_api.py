"""개별 작업과 구형 세션 호환, 삭제·종료 API를 OS 창 감지와 분리해 검증한다."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from shared.activity import ActiveWindow


class _NoWindowDetector:
    """detector=None의 Windows 기본 감지 대신 실제 창이 없는 상태를 명시한다."""

    def get_active_window_handle(self):
        """테스트 DB에 runner의 데스크톱 작업을 섞지 않는다."""
        return None


class _Detector:
    def get_active_window_handle(self):
        return 1

    def get_process_id(self, handle):
        return 1234

    def get_process_name(self, process_id):
        return "Code.exe"

    def normalize_app_name(self, process_name):
        return "Visual Studio Code"

    def get_window_title(self, handle):
        return "phase14.py"


def _save_activity(store, start, end, title="phase14.py"):
    return store.save_record(
        ActiveWindow("Visual Studio Code", "Code.exe", 1234, title),
        start,
        end,
        60_000,
    )


def test_timeline_and_archived_session_routes_after_reopening(tmp_path):
    """저장해 둔 구형 세션만 조회하며 인접한 새 작업과 자료를 자동 합치지 않는다."""
    db_path = tmp_path / "api.db"
    store = ActivityStore(db_path)
    start, end = "2026-11-19T09:00:00+00:00", "2026-11-19T09:05:00+00:00"
    archived_id = _save_activity(store, start, end)
    second_start = "2026-11-19T09:06:00+00:00"
    session_end = "2026-11-19T09:07:00+00:00"
    second_id = _save_activity(store, second_start, session_end)
    # 이전 버전이 실제로 저장했던 관계를 구성한 뒤 최신 저장소로 다시 연다.
    connection = store._connect()
    try:
        with connection:
            session_id = connection.execute(
                "INSERT INTO sessions(started_at, ended_at, created_at) VALUES (?, ?, ?)",
                (start, session_end, start),
            ).lastrowid
            connection.execute(
                "UPDATE activity_records SET session_id = ? WHERE id IN (?, ?)",
                (session_id, archived_id, second_id),
            )
    finally:
        connection.close()

    store = ActivityStore(db_path)
    new_id = _save_activity(store, "2026-11-19T09:08:00+00:00", "2026-11-19T09:10:00+00:00")
    document = store.save_document_record(
        tmp_path / "new.pdf", "새 자료", "2026-11-19T09:09:00+00:00", context_id=new_id,
    )
    app = create_app(
        activity_store=store,
        activity_tracker=ActivityTracker(store=store, detector=_NoWindowDetector()),
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "documents",
    )
    with TestClient(app) as client:
        timeline = client.get("/records/timeline").json()["data"]
        assert [row["id"] for row in timeline["records"]] == [new_id, second_id, archived_id]
        assert timeline["before"] is None
        materials = client.get(f"/records/{new_id}/materials").json()["data"]
        assert [item["id"] for item in materials["documents"]] == [document]

        sessions = client.get("/sessions").json()["data"]["sessions"]
        assert [(s["id"], s["activity_count"]) for s in sessions] == [(session_id, 2)]
        detail = client.get(f"/sessions/{session_id}").json()["data"]
        assert [row["id"] for row in detail["activities"]] == [archived_id, second_id]
        assert detail["activities_pagination"] == {
            "limit": 200, "offset": 0, "total": 2, "has_more": False
        }
        assert detail["materials"] == {"documents": [], "web_pages": []}
        assert client.delete(f"/records/{archived_id}").status_code == 200
        remaining = client.get(f"/sessions/{session_id}").json()["data"]["session"]
        assert remaining["activity_count"] == 1
        assert remaining["started_at"] == second_start
        assert client.delete(f"/records/{second_id}").status_code == 200
        assert client.get(f"/sessions/{session_id}").status_code == 404
        assert client.get(f"/records/{new_id}/materials").json()["data"] == materials
        assert client.get("/sessions/99999").status_code == 404
        assert client.get("/sessions/0").status_code == 422


def test_delete_activity_and_delete_all_api_require_correct_target_and_confirmation(tmp_path):
    store = ActivityStore(tmp_path / "delete.db")
    document_dir = tmp_path / "documents"
    document_dir.mkdir()
    activity_id = _save_activity(
        store,
        "2026-11-19T09:00:00+00:00",
        "2026-11-19T09:05:00+00:00",
    )
    stored_copy = document_dir / "stored.pdf"
    stored_copy.write_text("app-owned copy", encoding="utf-8")
    document_id = store.save_document_record(
        stored_copy,
        "document text",
        "2026-11-19T09:03:00+00:00",
        context_id=activity_id,
        stored_file_path=str(stored_copy),
    )
    app = create_app(
        activity_store=store,
        activity_tracker=ActivityTracker(store=store, detector=_NoWindowDetector()),
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=document_dir,
    )
    with TestClient(app) as client:
        missing = client.delete("/records/99999")
        assert missing.status_code == 404

        deleted = client.delete(f"/records/{activity_id}")
        assert deleted.status_code == 200
        assert store.get_record(activity_id) is None
        assert store.get_document_file_path(document_id) is None
        assert not stored_copy.exists()

        second_id = _save_activity(
            store,
            "2026-11-19T10:00:00+00:00",
            "2026-11-19T10:05:00+00:00",
        )
        all_delete_copy = document_dir / "all-delete.docx"
        all_delete_copy.write_text("stored copy", encoding="utf-8")
        store.save_document_record(
            all_delete_copy,
            "document text",
            "2026-11-19T10:03:00+00:00",
            context_id=second_id,
            stored_file_path=str(all_delete_copy),
        )
        confirm_required = client.delete("/records")
        assert confirm_required.status_code == 400
        assert store.get_record(second_id) is not None

        all_deleted = client.delete("/records?confirm=true")
        assert all_deleted.status_code == 200
        assert store.get_record(second_id) is None
        assert not all_delete_copy.exists()
        assert client.get("/sessions").json()["data"]["sessions"] == []


def test_app_shutdown_flushes_current_activity_once(tmp_path):
    store = ActivityStore(tmp_path / "shutdown.db")
    clock = [100.0]
    current_time = [datetime(2026, 11, 26, 8, 0, tzinfo=timezone.utc)]
    tracker = ActivityTracker(
        detector=_Detector(),
        clock=lambda: clock[0],
        now=lambda: current_time[0],
        store=store,
    )
    app = create_app(
        activity_store=store,
        activity_tracker=tracker,
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "documents",
    )
    with TestClient(app) as client:
        response = client.get("/activity/current")
        assert response.status_code == 200
        assert response.json()["data"]["record_id"] is None
        clock[0] += 2.0
        current_time[0] = datetime(2026, 11, 26, 8, 0, 2, tzinfo=timezone.utc)
        assert client.get("/activity/current").json()["data"]["record_id"]
        clock[0] += 88.0
        current_time[0] = datetime(2026, 11, 26, 8, 1, 30, tzinfo=timezone.utc)

    records = store.get_recent_records()
    assert len(records) == 1
    assert records[0].active_duration_ms == 90_000
    tracker.finish()
    assert len(store.get_recent_records()) == 1


def test_individual_document_and_browser_deletion_routes(tmp_path):
    store = ActivityStore(tmp_path / "source-delete.db")
    activity_id = _save_activity(
        store,
        "2026-11-19T09:00:00+00:00",
        "2026-11-19T09:05:00+00:00",
    )
    external_file = tmp_path / "user-original.pdf"
    external_file.write_text("original file", encoding="utf-8")
    document_id = store.save_document_record(
        external_file,
        "document text",
        "2026-11-19T09:02:00+00:00",
        context_id=activity_id,
    )
    browser_id = store.save_browser_source_record(
        "chrome", "https://example.com", "Example", "2026-11-19T09:03:00+00:00"
    )
    content_id = store.save_browser_content_record(
        browser_id, "page content", "2026-11-19T09:04:00+00:00"
    )
    store.save_search_source_and_chunks(
        source_kind="web",
        captured_at="2026-11-19T09:04:00+00:00",
        chunks=["indexed page body"],
        browser_source_id=browser_id,
    )
    app = create_app(
        activity_store=store,
        activity_tracker=ActivityTracker(store=store, detector=_NoWindowDetector()),
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "managed-documents",
    )
    with TestClient(app) as client:
        assert client.delete(f"/documents/{document_id}").status_code == 200
        assert external_file.exists(), "a user-owned original file must never be removed"

        assert client.delete(f"/browser/content/{content_id}").status_code == 200
        assert store.get_browser_content_record(browser_id) is None
        assert store.get_browser_source_record(browser_id) is not None
        connection = store._connect()
        try:
            assert connection.execute("SELECT COUNT(*) FROM search_sources").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM search_chunks").fetchone()[0] == 0
        finally:
            connection.close()

        assert client.delete(f"/browser/source/{browser_id}").status_code == 200
        assert store.get_browser_source_record(browser_id) is None
        assert client.delete(f"/browser/source/{browser_id}").status_code == 404


def test_search_endpoint_response_time_with_hundreds_of_records(tmp_path):
    """Exercise indexed metadata search at a modest realistic history size."""
    import time

    store = ActivityStore(tmp_path / "search-latency.db")
    for index in range(300):
        minute = index
        hour = 9 + minute // 60
        minute %= 60
        day = 19 + (hour // 24)
        hour %= 24
        start = f"2026-11-{day:02d}T{hour:02d}:{minute:02d}:00+00:00"
        end = f"2026-11-{day:02d}T{hour:02d}:{minute:02d}:30+00:00"
        _save_activity(store, start, end, f"phase14 benchmark {index}.py")

    app = create_app(
        activity_store=store,
        activity_tracker=ActivityTracker(store=store, detector=_NoWindowDetector()),
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "documents",
    )
    with TestClient(app) as client:
        started = time.perf_counter()
        response = client.get("/records/search?keyword=phase14&limit=20")
        elapsed = time.perf_counter() - started

    assert response.status_code == 200
    assert len(response.json()["data"]["records"]) == 20
    assert elapsed < 2.0

    reopened = ActivityStore(tmp_path / "search-latency.db")
    assert reopened.get_recent_sessions() == []

    restarted_app = create_app(
        activity_store=reopened,
        activity_tracker=ActivityTracker(store=reopened, detector=_NoWindowDetector()),
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "documents",
    )
    with TestClient(restarted_app) as restarted_client:
        first = restarted_client.get("/records/timeline").json()["data"]
        assert len(first["records"]) == 200
        assert first["before"] == first["records"][-1]["id"]
        second = restarted_client.get("/records/timeline", params={"before": first["before"]}).json()["data"]
        assert len(second["records"]) == 100
        assert second["before"] is None
        assert [row["window_title"] for row in first["records"] + second["records"]] == [
            f"phase14 benchmark {index}.py" for index in reversed(range(300))
        ]


def test_app_default_tracker_uses_injected_store_and_privacy_policy(tmp_path):
    from backend.privacy import PrivacyPolicy

    store = ActivityStore(tmp_path / "injected.db")
    policy = PrivacyPolicy()
    app = create_app(
        activity_store=store,
        privacy_policy=policy,
        # API·종료 검증의 입력 시점은 요청으로 제어하고 자동 폴링은 분리한다.
        collection_interval=None,
        browser_token="test-token",
        document_storage_dir=tmp_path / "documents",
    )

    assert app.state.activity_tracker._get_store() is store
    assert app.state.activity_tracker._privacy_policy is policy
    assert app.state.browser_privacy_policy is policy

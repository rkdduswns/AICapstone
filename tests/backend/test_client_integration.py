"""실제 추적기·정책·SQLite를 사용하여 Client용 API의 연결 경계를 검증한다."""

import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from backend.clipboard_collector import ClipboardCollector
from shared.browser import UrlBlockRule
from shared.browser_values import url_rules_etag

HEADERS = {"X-ContextTrace-Client": "desktop"}


@pytest.fixture
def runtime(tmp_path):
    """가상 창/시계/복사 원문만 주입하며 실제 API와 DB 구현은 교체하지 않는다."""
    clock = SimpleNamespace(tick=0.0, process="chrome.exe", title="가상 조사", reads=0,
                            text="가상 복사 내용")

    def process_name(pid):
        """차단·일시정지 경계에서 감지 호출 여부를 셀 수 있게 한다."""
        clock.reads += 1
        return clock.process

    detector = SimpleNamespace(
        get_active_window_handle=lambda: 1, get_process_id=lambda handle: 42,
        get_process_name=process_name, normalize_app_name=lambda name: name,
        get_window_title=lambda handle: clock.title,
    )
    store = ActivityStore(tmp_path / "activity.db")
    tracker = ActivityTracker(
        detector=detector, store=store, clock=lambda: clock.tick,
        now=lambda: datetime(2026, 10, 21, tzinfo=timezone.utc) + timedelta(seconds=clock.tick),
    )
    app = create_app(activity_tracker=tracker, activity_store=store, browser_token="test-token",
                     clipboard_reader=lambda: clock.text, collection_interval=None)
    return TestClient(app), clock, store, tracker


def confirm_window(client, clock):
    """가상 전경 창이 기준 시간을 채워 실제 작업 ID를 받은 뒤 해당 ID를 사용한다."""
    assert client.get("/activity/current").json()["data"]["record_id"] is None
    clock.tick += 2
    record_id = client.get("/activity/current").json()["data"]["record_id"]
    assert record_id
    return record_id


def test_settings_control_actual_collection_and_preserve_other_fields(runtime):
    """API에서 적용한 정책이 감지·저장에도 쓰이며 일시정지 시간은 작업 시간에 섞이지 않는다."""
    client, clock, store, tracker = runtime
    assert client.get("/activity/current").json()["data"]["collection_status"] == "collecting"
    clock.tick = 2
    assert client.get("/activity/current").json()["data"]["record_id"]
    response = client.put("/privacy/paused", json={"paused": True}, headers=HEADERS)
    assert response.json()["data"]["recording"] == {"allowed": False, "reason": "paused"}
    reads = clock.reads
    clock.tick = 100
    assert client.get("/activity/current").json()["data"]["window"] is None
    assert clock.reads == reads
    record = store.get_recent_records()[0]
    assert record.active_duration_ms == 2000
    assert len(store.get_recent_records()) == 1
    # 같은 목표값을 다시 보내도 새 기록을 만들지 않는다.
    client.put("/privacy/paused", json={"paused": True}, headers=HEADERS)
    assert len(store.get_recent_records()) == 1
    response = client.put("/privacy/blocked-processes",
                          json={"blocked_processes": [" CHROME.EXE ", "chrome.exe"]}, headers=HEADERS)
    assert response.json()["data"]["settings"]["blocked_processes"] == ["chrome.exe"]
    assert response.json()["data"]["settings"]["paused"] is True
    response = client.put("/privacy/paused", json={"paused": False}, headers=HEADERS)
    assert response.json()["data"]["recording"]["reason"] == "blocked_program"
    assert client.get("/activity/current").json()["data"]["collection_status"] == "blocked"
    assert len(store.get_recent_records()) == 1
    client.put("/privacy/blocked-processes", json={"blocked_processes": []}, headers=HEADERS)
    confirm_window(client, clock)
    clock.tick = 103
    tracker.finish()
    assert store.get_recent_records()[0].active_duration_ms == 3000


@pytest.mark.parametrize("body", [{"paused": "false"}, {"paused": 1},
                                  {"paused": False, "clipboard_enabled": True}])
def test_invalid_settings_do_not_change_state(runtime, body):
    """형식이 잘못되거나 다른 설정을 섞은 요청은 원래 정책을 바꾸지 않는다."""
    client, _, _, _ = runtime
    assert client.put("/privacy/paused", json=body, headers=HEADERS).status_code == 422
    assert client.get("/privacy").json()["data"]["settings"]["paused"] is False


@pytest.mark.parametrize("names", [["C:/private/app.exe"], ["*.exe"], ["browser"], [42]])
def test_invalid_process_rules_are_rejected(runtime, names):
    """경로·패턴·잘못된 타입을 실행 파일 차단 규칙으로 저장하지 않는다."""
    client, _, _, _ = runtime
    assert client.put("/privacy/blocked-processes", json={"blocked_processes": names},
                      headers=HEADERS).status_code == 422


@pytest.mark.parametrize("headers", [{}, {**HEADERS, "Origin": "https://example.test"}])
def test_browser_style_writes_are_denied(runtime, headers):
    """JSON 전송만으로 웹 페이지가 데스크톱의 수집 설정을 변경할 수 없게 한다."""
    client, _, _, _ = runtime
    assert client.put("/privacy/paused", json={"paused": True}, headers=headers).status_code == 403


def test_clipboard_uses_same_store_and_session_only(runtime):
    """목록·추적·복사 조회가 같은 DB를 쓰며 다른 작업의 복사 내용은 섞이지 않는다."""
    client, clock, store, _ = runtime
    assert client.get("/privacy").json()["data"]["settings"]["clipboard_enabled"] is False
    client.put("/privacy/clipboard", json={"clipboard_enabled": True}, headers=HEADERS)
    confirm_window(client, clock)
    clock.process = "word.exe"
    confirm_window(client, clock)
    records = client.get("/records/recent").json()["data"]["records"]
    assert len(records) == 2  # 현재 진행 중인 Word 세션도 같은 고정 ID로 조회된다.
    record_id = next(row["id"] for row in records if row["process_name"] == "chrome.exe")
    assert store.get_recent_clipboard_records()[0].application == "word.exe"
    response = client.get("/records/clipboard", params={"record_id": record_id})
    assert response.status_code == 200
    assert [row["text"] for row in response.json()["data"]["entries"]] == ["가상 복사 내용"]
    client.put("/privacy/clipboard", json={"clipboard_enabled": False}, headers=HEADERS)
    count = len(store.get_recent_clipboard_records())
    clock.text = "꺼진 뒤 내용"
    client.get("/activity/current")
    assert len(store.get_recent_clipboard_records()) == count
    assert client.get("/records/clipboard?record_id=999999").status_code == 404


@pytest.mark.parametrize("content", ["password=never-store", "person@example.test", "x" * 10001])
def test_sensitive_or_oversized_clipboard_is_not_stored(runtime, content):
    """Backend의 보호 판정을 통과하지 못한 원문은 DB에 저장하지 않는다."""
    client, clock, store, _ = runtime
    client.put("/privacy/clipboard", json={"clipboard_enabled": True}, headers=HEADERS)
    clock.text = content
    confirm_window(client, clock)
    assert store.get_recent_clipboard_records() == []


def test_clipboard_limit_and_missing_record_distinguish_empty(runtime):
    """초과 항목 표시와 빈 결과, 삭제된 작업을 서로 구분한다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    tracker.finish()
    record = store.get_recent_records()[0]
    assert client.get(f"/records/clipboard?record_id={record.id}").json()["data"]["entries"] == []
    for index in range(3):
        store.save_clipboard_record(record.application, record.started_at,
                                    f"2026-10-21T00:00:0{index}+00:00", str(index))
    data = client.get(f"/records/clipboard?record_id={record.id}&limit=2").json()["data"]
    assert data["has_more"] is True
    assert [row["text"] for row in data["entries"]] == ["2", "1"]
    assert client.get("/records/clipboard?record_id=-1").status_code == 422
    assert client.get("/records/recent?limit=21").status_code == 422


def test_clipboard_pages_keep_the_copied_activity_after_restart(runtime):
    """구형 키가 같은 두 작업에서도 실제 수집 시의 ID와 페이지 순서를 재시작 뒤 유지한다."""
    client, clock, store, tracker = runtime
    record_id = int(confirm_window(client, clock))
    activity = tracker.get_current_activity()
    other_id = store.save_record(activity.window, activity.timing.started_at, activity.timing.started_at, 2000)
    instant = datetime(2026, 10, 21, 5, tzinfo=timezone.utc)
    sequence = SimpleNamespace(value=1)
    collector = ClipboardCollector(
        tracker, enabled=True, clipboard_reader=lambda: "테스트 복사",
        clipboard_stamp=lambda: (sequence.value, activity.window.process_id), now=lambda: instant,
    )
    collected_ids = []
    for _ in range(24):
        sequence.value += 1
        collected_ids.append(str(collector.collect_once(activity)))
    other_copy = store.save_clipboard_record(activity.window.application, activity.timing.started_at,
                                             instant.isoformat(), "다른 작업", activity_record_id=other_id)
    reopened = ActivityStore(store._db_path)
    reader = TestClient(create_app(activity_store=reopened, collection_interval=None))
    query = {"record_id": record_id}
    first = reader.get("/records/clipboard", params=query).json()["data"]
    assert [row["id"] for row in first["entries"]] == sorted(collected_ids)[:20]
    assert first["has_more"] and first["next_cursor"] == first["entries"][-1]["id"]
    # 첫 페이지를 읽은 뒤 더 최근의 복사가 들어와도 이전 페이지를 반복하지 않는다.
    store.save_clipboard_record(activity.window.application, activity.timing.started_at,
                                (instant + timedelta(microseconds=1)).isoformat(), "새 복사", record_id)
    second = reader.get("/records/clipboard", params={**query, "cursor": first["next_cursor"]}).json()["data"]
    assert [row["id"] for row in second["entries"]] == sorted(collected_ids)[20:]
    assert not second["has_more"] and second["next_cursor"] is None
    assert reader.get("/records/clipboard", params={**query, "cursor": other_copy}).json()["data"]["entries"] == []
    assert reader.get("/records/clipboard", params={**query, "cursor": "invalid"}).status_code == 422
    reopened.delete_activity_record(record_id)
    assert [row.id for row in reopened.get_recent_clipboard_records()] == [other_copy]


def test_clipboard_retries_database_failure_with_original_activity_and_timestamp(runtime, monkeypatch):
    """일시적으로 DB에 쓸 수 없으면 같은 변경 번호를 성공할 때까지 소비하지 않는다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    activity = tracker.get_current_activity()
    instant = datetime(2026, 10, 21, 5, tzinfo=timezone.utc)
    state = SimpleNamespace(sequence=1, instant=instant)
    collector = ClipboardCollector(
        tracker, enabled=True, clipboard_reader=lambda: "재시도",
        clipboard_stamp=lambda: (state.sequence, activity.window.process_id), now=lambda: state.instant,
    )
    state.sequence += 1
    with monkeypatch.context() as patch:
        def unavailable(**_):
            raise OSError("test write failure")

        patch.setattr(store, "save_clipboard_record", unavailable)
        with pytest.raises(OSError):
            collector.collect_once(activity)
    state.instant += timedelta(seconds=3)
    assert collector.collect_once(activity) is not None
    assert collector.collect_once(activity) is None
    copies = store.get_record_clipboard(store.get_record(int(activity.record_id)), 20)
    assert [row.captured_at for row in copies] == [instant.isoformat()]


def test_shutdown_flushes_last_session(runtime):
    """창 전환이 없어도 Backend 정상 종료가 마지막 작업을 저장한다."""
    client, clock, store, _ = runtime
    with client:
        confirm_window(client, clock)
        clock.tick = 3
    assert store.get_recent_records()[0].active_duration_ms == 3000


def test_pause_blocks_browser_ingestion(runtime):
    """Client의 일시정지가 브라우저 수신 API에도 동일하게 적용된다."""
    client, _, store, _ = runtime
    client.put("/privacy/paused", json={"paused": True}, headers=HEADERS)
    response = client.post("/browser/source", headers={"Authorization": "Bearer test-token"},
                           json={"browser": "chrome", "url": "https://example.test/page",
                                 "page_title": "가상 페이지"})
    assert response.status_code == 403
    assert store.get_recent_browser_source_records() == []


def test_copy_before_dwell_is_read_only_after_confirmation(runtime):
    """최초 2초에는 본문을 열지 않고, 같은 창·같은 변경 번호에 한해 확정 뒤 수집한다."""
    _, clock, store, tracker = runtime
    state = SimpleNamespace(sequence=1, text="확정 전 복사")
    reads = []

    def read():
        reads.append(state.text)
        return state.text

    start = datetime(2026, 10, 21, tzinfo=timezone.utc)
    collector = ClipboardCollector(tracker, clipboard_reader=read,
                                   clipboard_stamp=lambda: (state.sequence, 42),
                                   now=lambda: start + timedelta(seconds=clock.tick))
    collector.set_enabled(True)
    assert collector.collect_once() is None
    clock.tick = 1
    state.sequence += 1
    assert collector.collect_once() is None
    assert not reads and not store.get_recent_records() and not store.get_recent_clipboard_records()
    clock.tick = 2
    assert collector.collect_once() is not None
    assert len(store.get_recent_records()) == 1
    saved, = store.get_recent_clipboard_records()
    assert saved.content == "확정 전 복사"
    assert saved.captured_at == (start + timedelta(seconds=1)).isoformat()
    assert collector.collect_once() is None

    state.sequence += 1
    state.text = "확정 뒤 복사"
    assert collector.collect_once() is not None
    assert reads == ["확정 전 복사", state.text]
    assert [row.content for row in store.get_recent_clipboard_records()] == [state.text, "확정 전 복사"]


def test_unconfirmed_copy_is_discarded_when_same_process_switches_windows(runtime, monkeypatch):
    """같은 제목·프로세스·감지 시각으로 다른 창에 들어가도 이전 복사를 넘겨 저장하지 않는다."""
    _, clock, store, tracker = runtime
    state = SimpleNamespace(sequence=1, handle=1)
    monkeypatch.setattr(tracker._detector, "get_active_window_handle", lambda: state.handle)
    collector = ClipboardCollector(
        tracker, enabled=True, clipboard_reader=lambda: pytest.fail("짧은 창의 본문을 읽었습니다."),
        clipboard_stamp=lambda: (state.sequence, 42),
    )
    state.sequence += 1
    assert collector.collect_once() is None
    state.handle = 2
    assert collector.collect_once() is None
    clock.tick = 2
    assert collector.collect_once() is None
    assert len(store.get_recent_records()) == 1
    assert not store.get_recent_clipboard_records()


def test_pending_copy_is_cleared_on_pause_and_only_newest_sequence_can_be_read(runtime):
    """대기 중 비활성 구간을 만나면 복사를 폐기하고 새 창에서는 덮어쓴 원문을 추측하지 않는다."""
    client, clock, store, _ = runtime
    state = SimpleNamespace(sequence=1, text="처음")
    collector = client.app.state.clipboard_collector
    collector._stamp = lambda: (state.sequence, 42)
    reads = []
    collector._clipboard_reader = lambda: reads.append(state.text) or state.text
    client.put("/privacy/clipboard", json={"clipboard_enabled": True}, headers=HEADERS)
    state.sequence += 1
    client.get("/activity/current")
    client.put("/privacy/paused", json={"paused": True}, headers=HEADERS)
    client.put("/privacy/paused", json={"paused": False}, headers=HEADERS)
    confirm_window(client, clock)
    assert not reads and not store.get_recent_clipboard_records()
    clock.title = "다음 창"
    for text in ("새 복사", "마지막 복사"):
        state.sequence += 1
        state.text = text
        client.get("/activity/current")
    assert not reads
    clock.tick += 2
    client.get("/activity/current")
    assert reads == ["마지막 복사"]
    assert [entry.content for entry in store.get_recent_clipboard_records()] == reads


def test_background_copies_between_regular_samples_keep_both_events(runtime):
    """정규 창 조회를 30초로 늦춰도 별도 API 조회 없이 두 복사를 감지하며, 유휴 중 창은 읽지 않는다."""
    _, clock, store, tracker = runtime
    state = SimpleNamespace(sequence=1)
    app = create_app(activity_tracker=tracker, activity_store=store, collection_interval=30,
                     clipboard_reader=lambda: f"복사 {state.sequence}")
    app.state.clipboard_collector._stamp = lambda: (state.sequence, 42)
    with TestClient(app) as client:
        confirm_window(client, clock)
        client.put("/privacy/clipboard", json={"clipboard_enabled": True}, headers=HEADERS)
        for count in (1, 2):
            state.sequence += 1
            deadline = time.monotonic() + 3
            while len(store.get_recent_clipboard_records()) != count:
                assert time.monotonic() < deadline
                time.sleep(0.01)
        reads = clock.reads
        time.sleep(0.25)
        assert clock.reads == reads
        assert [r.content for r in store.get_recent_clipboard_records()] == ["복사 3", "복사 2"]


def test_clipboard_sequence_and_owner_prevent_stale_association(runtime):
    """네이티브 경로와 같은 변경 번호·소유자 검증을 주입하여 오래된 내용을 제외한다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    stamp = SimpleNamespace(sequence=1, owner=42, text="가상 복사")
    collector = ClipboardCollector(tracker, clipboard_reader=lambda: stamp.text,
                                   clipboard_stamp=lambda: (stamp.sequence, stamp.owner))
    collector.set_enabled(True)
    assert collector.collect_once() is None
    stamp.sequence = 2
    assert collector.collect_once() is not None
    assert collector.collect_once() is None
    stamp.sequence, stamp.owner = 3, 999
    assert collector.collect_once() is None
    assert len(store.get_recent_clipboard_records()) == 1
    stamp.sequence, stamp.owner = 4, 42
    collector.reset_baseline()
    assert collector.collect_once() is None


def test_clipboard_retries_when_clipboard_is_temporarily_unavailable(runtime):
    """Windows 클립보드 잠금으로 한 번 읽지 못해도 같은 변경 번호를 다음 폴링에서 재시도한다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    state = SimpleNamespace(sequence=1, owner=42, attempts=0, time=0)

    def read():
        """첫 번째 폴링에서만 OS 클립보드가 잠긴 상태를 반환한다."""
        state.attempts += 1
        return None if state.attempts == 1 else "잠금 해제 뒤 복사한 내용"

    first_seen = datetime(2026, 10, 21, tzinfo=timezone.utc)
    collector = ClipboardCollector(
        tracker, clipboard_reader=read,
        clipboard_stamp=lambda: (state.sequence, state.owner),
        now=lambda: first_seen + timedelta(seconds=state.time),
    )
    collector.set_enabled(True)
    state.sequence = 2
    assert collector.collect_once() is None
    assert collector._last_sequence == 1
    state.time = 3
    assert collector.collect_once() is not None
    saved, = store.get_recent_clipboard_records()
    assert saved.content == "잠금 해제 뒤 복사한 내용"
    assert saved.captured_at == first_seen.isoformat()


def test_locked_clipboard_is_not_reassigned_to_another_window_of_same_process(runtime, monkeypatch):
    """프로세스·제목·시각이 같은 다른 창이라도 저장 ID가 달라지면 대기 중인 복사를 버린다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    state = SimpleNamespace(sequence=1, handle=1, reads=0)
    monkeypatch.setattr(tracker._detector, "get_active_window_handle", lambda: state.handle)

    def read():
        """첫 창에서 잠겼다가 다른 창에서 풀리는 상황을 재현한다."""
        state.reads += 1
        return None if state.reads == 1 else "새 복사"

    collector = ClipboardCollector(tracker, clipboard_reader=read,
                                   clipboard_stamp=lambda: (state.sequence, 42))
    collector.set_enabled(True)
    state.sequence = 2
    assert collector.collect_once() is None
    state.handle = 2
    assert collector.collect_once() is None
    assert len(store.get_recent_records()) == 1
    clock.tick += 2
    assert collector.collect_once() is None
    assert len(store.get_recent_records()) == 2
    assert store.get_recent_clipboard_records() == [] and state.reads == 1
    state.sequence = 3
    assert collector.collect_once() is not None and state.reads == 2


def test_clipboard_records_repeated_copy_events_with_same_text(runtime):
    """Windows 변경 번호가 다르면 같은 텍스트를 다시 복사한 이벤트도 각각 보존한다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    state = SimpleNamespace(sequence=1, owner=42)
    collector = ClipboardCollector(
        tracker, clipboard_reader=lambda: "같은 문장을 다시 복사",
        clipboard_stamp=lambda: (state.sequence, state.owner),
    )
    collector.set_enabled(True)
    state.sequence = 2
    assert collector.collect_once() is not None
    state.sequence = 3
    assert collector.collect_once() is not None
    assert [row.content for row in store.get_recent_clipboard_records()] == [
        "같은 문장을 다시 복사", "같은 문장을 다시 복사",
    ]


def test_ambiguous_legacy_session_does_not_mix_clipboard(runtime):
    """과거 스키마의 세션 키가 충돌하면 다른 작업의 복사 내용을 추측해서 반환하지 않는다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    tracker.finish()
    first = store.get_recent_records()[0]
    from shared.activity import ActiveWindow

    store.save_record(ActiveWindow(first.application, first.process_name, first.process_id, "다른 창"),
                      first.started_at, first.ended_at, 1000)
    store.save_clipboard_record(first.application, first.started_at, first.ended_at, "모호한 원문")
    data = client.get(f"/records/clipboard?record_id={first.id}").json()["data"]
    assert data["entries"] == []


def test_reopened_backend_reads_persisted_records(runtime):
    """새 Backend와 저장소 인스턴스를 만들어도 같은 DB의 저장 기록을 조회한다."""
    client, clock, store, tracker = runtime
    confirm_window(client, clock)
    clock.tick = 4
    tracker.finish()
    expected = client.get("/records/recent").json()["data"]["records"]
    reopened = ActivityStore(store._db_path)
    next_client = TestClient(create_app(activity_store=reopened, collection_interval=None))
    assert next_client.get("/records/recent").json()["data"]["records"] == expected


def test_url_rules_are_persisted_and_block_browser_source_and_content(runtime):
    """URL 규칙은 재조회 가능한 상태로 저장되고 차단 주소의 메타데이터·본문 수집을 막는다."""
    client, _, store, _ = runtime
    headers = {"Authorization": "Bearer test-token"}
    rule = {"kind": "domain", "value": "example.test"}

    response = client.put("/privacy/blocked-urls", json={"blocked_urls": [rule]}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["data"]["settings"]["blocked_urls"] == [rule]
    assert client.get("/privacy").json()["data"]["settings"]["blocked_urls"] == [rule]

    blocked = client.post("/browser/source", headers=headers,
                          json={"browser": "chrome", "url": "https://sub.example.test/private",
                                "page_title": "차단 페이지"})
    assert blocked.status_code == 403
    assert store.get_recent_browser_source_records() == []

    allowed = client.post("/browser/source", headers=headers,
                          json={"browser": "chrome", "url": "https://other.test/page",
                                "page_title": "허용 페이지"})
    assert allowed.status_code == 200
    source_id = allowed.json()["data"]["id"]

    # 수집된 URL이 나중에 차단되면 이미 만들어진 출처의 본문도 추가할 수 없다.
    exact_rule = {"kind": "exact", "value": "https://other.test/page"}
    response = client.put(
        "/privacy/blocked-urls", json={"blocked_urls": [exact_rule]}, headers=HEADERS
    )
    assert response.status_code == 200
    content = client.post("/browser/content", headers=headers,
                          json={"browser_source_id": source_id, "content_text": "차단된 본문"})
    assert content.status_code == 403
    assert store.get_browser_content_record(source_id) is None

    # 빈 목록은 명시적인 전체 차단 해제다.
    response = client.put("/privacy/blocked-urls", json={"blocked_urls": []}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["data"]["settings"]["blocked_urls"] == []

    # 규칙은 같은 SQLite DB를 다시 연 Backend에서도 복원된다.
    client.put("/privacy/blocked-urls", json={"blocked_urls": [rule]}, headers=HEADERS)
    reopened = ActivityStore(store._db_path)
    next_client = TestClient(create_app(
        activity_store=reopened, browser_token="test-token", collection_interval=None,
    ))
    restored = next_client.get("/privacy").json()["data"]["settings"]["blocked_urls"]
    assert restored == [rule]
    blocked_again = next_client.post(
        "/browser/source", headers=headers,
        json={"browser": "chrome", "url": "https://child.example.test/again", "page_title": "차단"},
    )
    assert blocked_again.status_code == 403


def test_exact_rule_matches_the_captured_address_before_creating_a_source(runtime):
    """목록에서 차단한 실제 저장 URL은 다음 방문에 쿼리·fragment가 붙어도 다시 저장하지 않는다."""
    client, _, store, _ = runtime
    headers = {"Authorization": "Bearer test-token"}
    base = "https://example.test/page"
    page = {"browser": "chrome", "url": base + "?q=one#intro", "page_title": "페이지"}
    captured = client.post("/browser/source", headers=headers, json=page)
    assert captured.status_code == 200
    saved = captured.json()["data"]["url"]
    assert saved == base

    def block_exact(url):
        rules = {"blocked_urls": [{"kind": "exact", "value": url}]}
        assert client.put("/privacy/blocked-urls", json=rules, headers=HEADERS).status_code == 200

    block_exact(saved)
    revisit = client.post("/browser/source", headers=headers, json={**page, "url": base + "?q=two#next"})
    assert revisit.status_code == 403
    assert len(store.get_recent_browser_source_records()) == 1

    # 사용자가 직접 입력한 쿼리 한정 규칙은 원문 주소에서만 일치한다.
    block_exact(page["url"])
    assert client.post("/browser/source", headers=headers, json=page).status_code == 403
    allowed = client.post("/browser/source", headers=headers, json={**page, "url": base + "?q=other"})
    assert allowed.status_code == 200


def test_blocked_browser_without_record_id_cannot_save_sources_or_content(runtime):
    """구형 확장도 프로그램 차단 이후에는 독립 URL 또는 본문을 저장할 수 없다."""
    client, _, store, _ = runtime
    headers = {"Authorization": "Bearer test-token"}
    page = {"browser": "chrome", "url": "https://example.test/page", "page_title": "페이지"}
    first = client.post("/browser/source", headers=headers, json=page)
    assert first.status_code == 200
    source_id = first.json()["data"]["id"]
    assert client.put("/privacy/blocked-processes", json={"blocked_processes": ["chrome.exe"]},
                      headers=HEADERS).status_code == 200
    assert client.post("/browser/source", headers=headers, json=page).status_code == 403
    response = client.post("/browser/content", headers=headers, json={
        "browser_source_id": source_id, "content_text": "저장하지 않을 본문",
    })
    assert response.status_code == 403
    assert len(store.get_recent_browser_source_records()) == 1
    assert store.get_browser_content_record(source_id) is None


def test_stale_url_rules_precondition_preserves_other_clients_edit(runtime):
    """같은 목록을 읽은 두 편집 중 뒤늦은 PUT은 먼저 반영된 차단 규칙을 지우지 않는다."""
    client, _, store, _ = runtime
    path = "/privacy/blocked-urls"
    initial = client.get("/privacy").json()["data"]["settings"]["blocked_urls"]
    before = url_rules_etag([UrlBlockRule(**rule) for rule in initial])
    first = {"kind": "domain", "value": "first.example"}
    second = {"kind": "domain", "value": "second.example"}
    headers = {**HEADERS, "If-Match": before}

    assert client.put(path, headers=headers, json={"blocked_urls": [first]}).status_code == 200
    stale = client.put(path, headers=headers, json={"blocked_urls": [second]})
    assert stale.status_code == 412
    assert store.load_privacy_settings().blocked_urls == [UrlBlockRule(**first)]
    current = client.get("/privacy").json()["data"]["settings"]["blocked_urls"]
    assert current == [first]

    # 최신 목록을 다시 읽어 보내면 기존 차단을 보존하며 새 규칙을 추가할 수 있다.
    headers["If-Match"] = url_rules_etag([UrlBlockRule(**rule) for rule in current])
    saved = client.put(path, headers=headers, json={"blocked_urls": [*current, second]})
    assert saved.status_code == 200
    assert saved.json()["data"]["settings"]["blocked_urls"] == [first, second]


def test_invalid_url_block_rules_are_rejected(runtime):
    """경로·와일드카드·잘못된 주소는 차단 규칙으로 저장하지 않는다."""
    client, _, _, _ = runtime
    for rule in (
        {"kind": "domain", "value": "*.example.test"},
        {"kind": "exact", "value": "file:///private"},
        {"kind": "prefix", "value": "https://example.test/private?secret=1"},
    ):
        response = client.put(
            "/privacy/blocked-urls", json={"blocked_urls": [rule]}, headers=HEADERS
        )
        assert response.status_code == 422


def test_sensitive_browser_content_is_denied(runtime):
    """기존 브라우저 수신 API도 공유 정책으로 저장 전에 민감 텍스트를 거부한다."""
    client, _, store, _ = runtime
    headers = {"Authorization": "Bearer test-token"}
    source = client.post("/browser/source", headers=headers,
                         json={"browser": "chrome", "url": "https://example.test/page",
                               "page_title": "가상 문서"}).json()["data"]["id"]
    response = client.post("/browser/content", headers=headers,
                           json={"browser_source_id": source, "content_text": "secret=do-not-save"})
    assert response.status_code == 403
    assert store.get_browser_content_record(source) is None


def test_own_window_is_excluded_before_title_read(runtime):
    """자기 창과 그 대화상자는 제목·작업 행 없이 처리하고 다른 Python 창은 기록한다."""
    client, clock, store, tracker = runtime
    detector = tracker._detector
    clock.process = "강써치-Client.EXE"
    original = detector.get_window_title
    detector.get_window_title = lambda handle: pytest.fail("excluded window title read")
    for own in [False, True]:
        if own:
            clock.process = "python.exe"
            detector.is_gangsearch_window = lambda _: True
        data = client.get("/activity/current").json()["data"]
        assert data["collection_status"] == "self_excluded" and data["window"] is None
    assert not store.get_recent_records()
    detector.is_gangsearch_window = lambda _: False
    detector.get_window_title = original
    assert client.get("/activity/current").json()["data"]["collection_status"] == "collecting"


def test_self_focus_retains_display_only_and_resumes_detection(runtime):
    """자기 창 동안 직전 창·시간은 고정하고 클립보드·브라우저를 지난 작업에 붙이지 않는다."""
    from client.activity_client import read_activity
    from client.privacy_client import read_privacy

    client, clock, store, _ = runtime
    client.put("/privacy/clipboard", json={"clipboard_enabled": True}, headers=HEADERS)
    clock.tick = 2
    previous = read_activity(client.get("/activity/current").content)
    clock.process = "강써치-Client.exe"
    clock.text = "저장하면 안 되는 강써치 텍스트"
    clock.tick = 3
    first = read_activity(client.get("/activity/current").content)
    clock.tick = 90
    assert read_activity(client.get("/activity/current").content) == first
    assert (first.collection_status, first.window, first.timing, first.record_id) == (
        "self_excluded", previous.window, previous.timing, None)
    privacy = read_privacy(client.get("/privacy").content)
    assert not privacy.recording.allowed and privacy.recording.reason == "self_excluded"
    assert len(store.get_recent_records()) == 1
    assert store.get_recent_records()[0].active_duration_ms == 3000
    assert all(row.content != clock.text for row in store.get_recent_clipboard_records())
    assert client.post("/browser/source", headers={"Authorization": "Bearer test-token"},
                       json={"browser": "chrome", "url": "https://example.test", "page_title": "자료",
                             "record_id": int(previous.record_id)}).status_code == 409
    clock.process, clock.title = "notepad.exe", "새 문서"
    after = read_activity(client.get("/activity/current").content)
    assert after.window.window_title == "새 문서" and after.record_id is None
    assert after.timing.active_duration_ms == 0


@pytest.mark.parametrize("boundary", ["pause", "block", "delete"])
def test_self_focus_does_not_restore_private_or_deleted_activity(runtime, boundary):
    """정책 변경·삭제는 표시 전용 직전 창도 무효화한다."""
    client, clock, _, tracker = runtime
    record_id = confirm_window(client, clock)
    clock.process = "강써치-Client.exe"
    assert client.get("/activity/current").json()["data"]["window"] is not None
    if boundary == "delete":
        tracker.discard_deleted_record(int(record_id))
    elif boundary == "block":
        client.put("/privacy/blocked-processes", json={"blocked_processes": ["chrome.exe"]}, headers=HEADERS)
    else:
        client.put("/privacy/paused", json={"paused": True}, headers=HEADERS)
        assert client.get("/activity/current").json()["data"]["collection_status"] == "paused"
        client.put("/privacy/paused", json={"paused": False}, headers=HEADERS)
    assert client.get("/activity/current").json()["data"]["window"] is None

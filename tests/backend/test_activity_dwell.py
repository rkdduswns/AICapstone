"""실제 대기 없이 창 전환, 2초 경계, 원본 경로 확인의 저장 시점을 검증한다."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker


@pytest.fixture
def foreground(tmp_path):
    """Windows 창 관측과 시계만 바꾸고 작업은 실제 임시 DB에 저장한다."""
    state = SimpleNamespace(tick=0.0, handle=11, process="winword.exe", title="문서",
                            path=r"C:\자료\보고서.docx", resolved=[])
    epoch = datetime(2026, 12, 8, tzinfo=timezone.utc)

    def resolve(handle, process, title, policy):
        state.resolved.append((handle, title))
        return state.path

    detector = SimpleNamespace(
        get_active_window_handle=lambda: state.handle,
        get_process_id=lambda _h: 33,
        get_process_name=lambda _pid: state.process,
        normalize_app_name=lambda name: name,
        get_window_title=lambda _h: state.title,
        get_original_path=resolve,
    )
    store = ActivityStore(tmp_path / "activity.db")
    tracker = ActivityTracker(
        detector=detector, store=store, clock=lambda: state.tick,
        now=lambda: epoch + timedelta(seconds=state.tick),
    )
    return state, tracker, store


def test_dwell_checks_same_window_before_persisting_or_resolving_file(foreground):
    """로딩 창·짧은 방문은 경로도 조회하지 않고 2초가 된 실제 문서만 저장한다."""
    state, tracker, store = foreground
    for tick, title in ((0, "앱 시작"), (0.5, "파일 여는 중"), (1, "보고서"), (2.999, "보고서")):
        state.tick, state.title = tick, title
        pending = tracker.get_current_activity()
        assert pending.record_id is None and pending.window.original_file_path is None
    assert store.get_recent_records() == [] and state.resolved == []

    state.tick = 3
    confirmed = tracker.get_current_activity()
    record, = store.get_recent_records()
    assert confirmed.record_id == str(record.id) and record.original_file_path == state.path
    assert record.started_at == "2026-12-08T00:00:01+00:00" and record.active_duration_ms == 2000
    assert state.resolved == [(11, "보고서")]

    state.tick, state.handle = 4, 12
    assert tracker.get_current_activity().record_id is None
    tracker.finish()
    record, = store.get_recent_records()
    assert record.active_duration_ms == 3000 and state.resolved == [(11, "보고서")]


@pytest.mark.parametrize("interruption", ["switch", "paused", "blocked", "self", "idle", "shutdown"])
def test_unconfirmed_time_does_not_survive_an_interruption(foreground, interruption):
    """다음 관측이 중단·다른 창이면 지난 시간을 이전 창의 활성 시간으로 추측하지 않는다."""
    state, tracker, store = foreground
    assert tracker.get_current_activity().record_id is None
    state.tick = 5
    if interruption == "switch":
        state.handle = 12
    elif interruption == "paused":
        tracker.privacy_policy.collection_paused = True
    elif interruption == "blocked":
        tracker.privacy_policy.blocked_applications.add(state.process)
    elif interruption == "self":
        state.process = "강써치-client.exe"
    elif interruption == "idle":
        state.handle = 0

    if interruption == "shutdown":
        tracker.finish()
    else:
        assert tracker.get_current_activity().record_id is None
    assert not store.get_recent_records() and not state.resolved

    state.process, state.handle = "winword.exe", 11
    tracker.privacy_policy.blocked_applications.clear()
    tracker.privacy_policy.collection_paused = False
    assert tracker.get_current_activity().record_id is None
    state.tick = 7
    assert tracker.get_current_activity().record_id is not None


def test_temporary_path_failure_keeps_id_but_verified_replacement_starts_new_dwell(foreground):
    """같은 창의 경로만 잠시 누락된 경우와 실제로 다른 문서를 확인한 경우를 구분한다."""
    state, tracker, store = foreground
    tracker.get_current_activity()
    state.tick = 2
    first = tracker.get_current_activity().record_id
    assert first is not None
    for path in (None, state.path):
        state.tick += 1
        state.path = path
        assert tracker.get_current_activity().record_id == first

    state.tick, state.path = 5, r"C:\다른폴더\보고서.docx"
    pending = tracker.get_current_activity()
    assert pending.record_id is None and pending.window.original_file_path is None
    state.tick = 6.99
    assert tracker.get_current_activity().record_id is None
    state.tick = 7
    second = tracker.get_current_activity().record_id
    assert second is not None and second != first
    assert store.get_record(int(second)).original_file_path == state.path
    assert store.get_record(int(second)).active_duration_ms == 2000


def test_path_replacement_waits_for_the_same_verified_path(foreground):
    """이름이 같은 다른 문서는 새 경로가 다시 확인되기 전에 작업이나 본문을 저장하지 않는다."""
    state, tracker, store = foreground
    tracker.get_current_activity()
    state.tick = 2
    assert tracker.get_current_activity().record_id is not None
    state.tick, state.path = 3, r"C:\B\보고서.docx"
    assert tracker.get_current_activity().record_id is None
    state.tick, state.path = 5, None
    assert tracker.get_current_activity().record_id is None
    state.tick, state.path = 6, r"C:\C\보고서.docx"
    assert tracker.get_current_activity().record_id is None
    state.tick = 8
    second = tracker.get_current_activity().record_id
    assert second is not None and len(store.get_recent_records()) == 2
    record = store.get_record(int(second))
    assert record.original_file_path == state.path and record.active_duration_ms == 2000

"""The installer may set defaults only while creating its first database."""

from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.activity_tracker import ActivityTracker
from backend.app import create_app
from backend.privacy_settings import StoredPrivacySettings


def test_installer_pause_precedes_detection_and_survives_cancel_and_restart(tmp_path):
    path = tmp_path / "activity.db"
    store = ActivityStore(path, pause_new_database=True)
    assert store.load_privacy_settings().paused
    probes = []
    detector = SimpleNamespace(get_active_window_handle=lambda: probes.append("window"))
    # Closing the initial wizard without a choice never writes an unpaused preference.
    reopened = ActivityStore(path)
    tracker = ActivityTracker(detector=detector, store=reopened)
    with TestClient(create_app(activity_tracker=tracker, activity_store=reopened,
                               clipboard_reader=lambda: None, collection_interval=None)) as api:
        assert api.get("/activity/current").json()["data"]["collection_status"] == "paused"
        assert api.get("/privacy").json()["data"]["settings"]["paused"]
        assert not probes
        response = api.put("/privacy/paused", json={"paused": False},
                           headers={"X-ContextTrace-Client": "desktop"})
        assert response.status_code == 200
        assert probes
    assert not ActivityStore(path, pause_new_database=True).load_privacy_settings().paused


def test_reinstall_preserves_old_database_and_protection_choices(tmp_path):
    path = tmp_path / "activity.db"
    legacy = ActivityStore(path)
    assert legacy.load_privacy_settings() is None
    assert ActivityStore(path, pause_new_database=True).load_privacy_settings() is None
    defaults = StoredPrivacySettings(paused=False, blocked_processes=[], clipboard_enabled=False)
    for paused in (True, False):
        previous = legacy.update_privacy_settings(
            {"paused": paused, "blocked_processes": ["private.exe"], "clipboard_enabled": True}, defaults
        )
        assert ActivityStore(path, pause_new_database=True).load_privacy_settings() == previous

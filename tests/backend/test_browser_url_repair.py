"""Recover only the selected historical source, including retries and stored evidence."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.activity_store import ActivityStore
from backend.app import create_app
from shared.activity import ActiveWindow
from shared.browser import UrlBlockRule

BASE = "https://www.gameple.co.kr/news/articleView.html"
ARTICLE = BASE + "?idxno=13579"
WHEN = "2026-01-01T11:00:00+00:00"
HEADERS = {"X-ContextTrace-Client": "desktop"}


@pytest.fixture
def history(tmp_path):
    path = tmp_path / "history.db"
    store = ActivityStore(path)
    browser = ActiveWindow("Chrome", "chrome.exe", 100, "Synthetic article")
    rec, other = [store.save_record(browser, WHEN, WHEN, 3000) for _ in range(2)]
    src = store.save_browser_source_record("chrome", BASE, browser.window_title, WHEN, rec)
    sibling = store.save_browser_source_record("chrome", BASE, browser.window_title, WHEN, rec)
    other_src = store.save_browser_source_record("chrome", BASE, browser.window_title, WHEN, other)
    app = create_app(activity_store=store, collection_interval=None, clipboard_reader=lambda: None)
    with TestClient(app) as api:
        yield SimpleNamespace(
            path=path, store=store, rec=rec, other=other, src=src, sibling=sibling,
            other_src=other_src, api=api, policy=app.state.browser_privacy_policy,
            route=f"/records/{rec}/browser-url",
            body={"source_id": src, "expected_url": BASE, "corrected_url": ARTICLE},
        )


def test_recovers_selected_source_persistently_without_changing_its_timestamp(history):
    h = history
    response = h.api.put(h.route, headers=HEADERS, json=h.body)
    assert response.status_code == 200
    assert response.json()["data"] == {"record_id": str(h.rec), "source_id": h.src, "url": ARTICLE}
    reopened = ActivityStore(h.path)
    selected = reopened.get_record_browser(h.rec, h.src)
    assert (selected.id, selected.captured_at, selected.url) == (h.src, WHEN, ARTICLE)
    assert reopened.get_record_browser(h.rec, h.sibling).url == BASE
    assert reopened.get_record_browser(h.other, h.other_src).url == BASE
    # A delayed identical request may arrive after a new body has been attached.
    reopened.save_browser_content_record(h.src, "Text from the corrected address.", WHEN)
    assert h.api.put(h.route, headers=HEADERS, json=h.body).status_code == 200
    stale = {**h.body, "corrected_url": BASE + "?idxno=2468"}
    assert h.api.put(h.route, headers=HEADERS, json=stale).status_code == 409
    assert reopened.get_record_browser(h.rec, h.src).url == ARTICLE


@pytest.mark.parametrize("kind", ["body", "index"])
def test_existing_evidence_prevents_changing_its_origin(history, kind):
    h = history
    if kind == "body":
        h.store.save_browser_content_record(h.src, "Original evidence", WHEN)
    else:
        with closing(sqlite3.connect(h.path)) as db, db:
            db.execute("INSERT INTO search_sources(source_kind,browser_source_id,context_id,captured_at)"
                       " VALUES ('web',?,?,?)", (h.src, h.rec, WHEN))
    assert h.api.put(h.route, headers=HEADERS, json=h.body).status_code == 409
    assert h.store.get_record_browser(h.rec, h.src).url == BASE


@pytest.mark.parametrize(("change", "status"), [
    ({"corrected_url": BASE}, 422),
    ({"corrected_url": BASE + "?idxno=1&idxno=2"}, 422),
    ({"corrected_url": BASE + "?idxno=abc"}, 422),
    ({"corrected_url": "https://example.test/news/articleView.html?idxno=13579"}, 422),
    ({"corrected_url": ARTICLE.replace("https://", "https://account@")}, 403),
    ({"corrected_url": ARTICLE + "&access_token=private-test"}, 403),
    ({"expected_url": BASE + "?idxno=123"}, 422),
])
def test_invalid_or_sensitive_replacement_does_not_change_the_source(history, change, status):
    h = history
    assert h.api.put(h.route, headers=HEADERS, json={**h.body, **change}).status_code == status
    assert h.store.get_record_browser(h.rec, h.src).url == BASE


def test_requires_desktop_caller_existing_link_and_allowed_policy(history):
    h = history
    assert h.api.put(h.route, json=h.body).status_code == 403
    browser_headers = {**HEADERS, "Origin": "https://example.test"}
    assert h.api.put(h.route, headers=browser_headers, json=h.body).status_code == 403
    assert h.api.put(h.route, headers=HEADERS, json={**h.body, "source_id": h.other_src}).status_code == 404
    h.policy.collection_paused = True
    assert h.api.put(h.route, headers=HEADERS, json=h.body).status_code == 403
    h.policy.collection_paused = False
    h.policy.blocked_applications.add("chrome.exe")
    assert h.api.put(h.route, headers=HEADERS, json=h.body).status_code == 403
    h.policy.blocked_applications.clear()
    h.policy.blocked_urls.append(UrlBlockRule("exact", ARTICLE))
    assert h.api.put(h.route, headers=HEADERS, json=h.body).status_code == 403
    assert h.store.get_record_browser(h.rec, h.src).url == BASE

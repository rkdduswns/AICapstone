"""탭 이동과 재시작 뒤에도 메뉴·기록 검색·상세가 원래 페이지를 여는지 검증한다."""

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from client.application_window import ApplicationWindow
from client.record_details import RecordDetailsDialog


@pytest.fixture
def app():
    """윈도우를 다시 만들어도 하나의 Qt 이벤트 루프를 유지한다."""
    return QApplication.instance() or QApplication([])


def test_management_drag_keeps_actions_aligned_after_restart(app):
    """실제 마우스 드래그와 역방향 이동 모두 메뉴 항목과 선택한 페이지를 유지한다."""
    shell = ApplicationWindow()
    shell.show()
    shell.show_management()
    app.processEvents()
    tabs = shell.management.tabs
    bar = tabs.tabBar()
    history = shell.management_actions[0]
    start = bar.tabRect(0).center()
    # 드래그 중인 탭의 오른쪽 모서리가 다음 탭의 중간을 넘도록 움직인다.
    end = start + QPoint(bar.tabRect(1).width() * 3 // 4, 0)
    QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(bar, end)
    QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=end)
    assert tabs.indexOf(shell.management.history) == 1
    assert tabs.currentWidget() is shell.management.history
    assert shell.management_actions[1] is history
    bar.moveTab(1, tabs.count() - 1)
    assert shell.search.main_menu.actions()[-1] is history
    setup = shell.search.main_menu.addAction("통합 설정")
    bar.moveTab(tabs.count() - 1, 0)
    bar.moveTab(0, tabs.count() - 1)
    assert shell.search.main_menu.actions()[-2:] == [history, setup]
    shell.show_search()
    history.trigger()
    assert tabs.currentWidget() is shell.management.history
    shell.close()

    reopened = ApplicationWindow()
    assert reopened.management.tabs.widget(0) is reopened.management.recent
    assert reopened.management.tabs.widget(tabs.count() - 1) is reopened.management.history
    for index, action in reopened.management_actions.items():
        assert action.text() == reopened.management.tabs.tabText(index)
        action.trigger()
        assert reopened.management.tabs.currentIndex() == index


def test_nested_order_and_reordered_record_search(app, monkeypatch):
    """검색 결과·최근 기록·차단 규칙·별도 상세 창의 순서는 별개로 저장된다."""
    shell = ApplicationWindow()
    view = shell.management
    detail = RecordDetailsDialog(8765, "8", "합성 기록", view)
    for tabs in (view.tabs, view.search.results, view.privacy.rule_tabs, view.recent.detail_tabs, detail.tabs):
        assert tabs.isMovable()
        tabs.tabBar().moveTab(tabs.count() - 1, 0)
    shell.close()

    reopened = ApplicationWindow()
    view = reopened.management
    assert view.tabs.widget(0) is view.privacy
    assert view.privacy.rule_tabs.widget(0) is view.privacy.urls
    assert view.recent.detail_tabs.widget(0) is view.recent.document_content
    detail = RecordDetailsDialog(8765, "9", "다른 합성 기록", view)
    assert detail.tabs.widget(0) is detail.clipboard
    search = view.search
    assert search.results.widget(0) is search.semantic
    search.set_connected(True)
    requests = []
    monkeypatch.setattr(search.client, "search", requests.append)
    monkeypatch.setattr(search.semantic, "submit", lambda *_: pytest.fail("의미 검색이 호출됨"))
    reopened.search.query.setText("제목")
    reopened.search.records_button.click()
    assert view.tabs.currentWidget() is search
    assert search.results.currentWidget() is search.record_results
    assert requests[0].keyword == "제목"


def test_saved_order_ignores_unknown_duplicates_and_appends_new_tabs(app, tab_settings):
    """버전이 바뀌거나 저장값이 손상돼도 전체 탭을 한 번씩 복원한다."""
    tab_settings.setValue("tabs/management", ["search", "removed", "recent", "search"])
    tab_settings.setValue("tabs/search", "broken")
    shell = ApplicationWindow()
    view = shell.management
    assert [view.tabs.widget(i) for i in range(view.tabs.count())] == [
        view.search, view.recent, view.history, view.current_activity_tab, view.privacy,
    ]
    assert view.search.results.widget(0) is view.search.record_results


def test_dragging_selected_web_source_preserves_body_and_restores_page_key(app, monkeypatch):
    """웹 탭의 제목이 바뀌어도 선택한 본문을 다시 요청하지 않고 순서만 복원한다."""
    shell = ApplicationWindow()
    dialog = RecordDetailsDialog(8765, "7", "합성 기록", shell)
    calls = []
    monkeypatch.setattr(dialog.web_client, "fetch", lambda *args: calls.append(args))
    dialog.show_web_source("7", "3", "가상 페이지")
    dialog.web.setPlainText("저장한 기사")
    dialog.tabs.tabBar().moveTab(dialog.tabs.indexOf(dialog.web), 0)
    assert dialog.tabs.tabText(0) == "선택한 웹 본문"
    assert dialog.web.toPlainText() == "저장한 기사"
    assert calls == [("7", "가상 페이지", "3")]
    reopened = RecordDetailsDialog(8765, "8", "다른 합성 기록", shell)
    assert reopened.tabs.widget(0) is reopened.web
    assert reopened.tabs.tabText(0) == "최신 웹 본문"

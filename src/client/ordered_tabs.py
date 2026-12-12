"""화면마다 사용자가 정한 탭 순서를 복원하고 드래그한 결과를 저장한다."""

from PySide6.QtCore import QSettings, Signal
from PySide6.QtWidgets import QTabWidget, QWidget


class OrderedTabs(QTabWidget):
    """표시 문구가 바뀌어도 같은 페이지를 찾도록 탭마다 고정 키를 사용한다."""

    page_changed = Signal(int)

    def __init__(self, group: str, pages: dict[str, tuple[QWidget, str]]) -> None:
        super().__init__()
        self._settings = QSettings("GangSearch", "Desktop")
        self._order_key = f"tabs/{group}"
        saved = self._settings.value(self._order_key, [])
        if not isinstance(saved, list):
            saved = []
        # 삭제된 탭과 중복 키는 건너뛰고 새 탭은 기본 순서대로 뒤에 붙인다.
        known = [key for key in saved if isinstance(key, str) and key in pages]
        for key in dict.fromkeys([*known, *pages]):
            page, label = pages[key]
            index = self.addTab(page, label)
            self.tabBar().setTabData(index, key)
            self.setTabToolTip(index, "드래그해서 탭 순서 변경")
        self.setMovable(True)
        self.tabBar().tabMoved.connect(self._save_order)
        self._current_page = self.currentWidget()
        self.currentChanged.connect(self._notify_page_change)

    def _notify_page_change(self, index: int) -> None:
        """Qt는 위치만 바뀌어도 currentChanged를 보내므로 본문 조회는 실제 전환 때만 갱신한다."""
        if self.currentWidget() is not self._current_page:
            self._current_page = self.currentWidget()
            self.page_changed.emit(index)

    def _save_order(self) -> None:
        """닫기까지 기다리지 않고 새 창을 열 때도 같은 순서를 읽을 수 있게 한다."""
        bar = self.tabBar()
        self._settings.setValue(self._order_key, [bar.tabData(i) for i in range(bar.count())])

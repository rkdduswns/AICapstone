"""명시적 조건을 제출하고 원본 기록의 출처·열람 시각을 확인하는 검색 화면."""

from dataclasses import asdict
from datetime import date

from PySide6.QtCore import QDate, QSize, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from client.ordered_tabs import OrderedTabs
from client.record_details import RecordDetailsDialog
from client.search_client import SearchClient, local_date_range, read_search_request
from client.search_presentation import chunk_detail, valid_record_id
from client.semantic_search_widget import SemanticSearchInput, SemanticSearchWidget
from client.time_values import format_duration, format_timestamp
from client.window_geometry import fit_window
from shared.records import ContextRecord
from shared.search import MAX_SEARCH_KEYWORD, MAX_SEARCH_PROCESS, SearchRequest, SearchResults
from shared.semantic_search import MAX_SEMANTIC_QUERY_LENGTH


class SearchWidget(QWidget):
    """입력과 결과를 분리하고 조건 변경·취소·연결 변경에서 이전 결과를 정리한다."""

    def __init__(self, port: int, parent: QWidget | None = None) -> None:
        """수동 검색 폼·읽기 전용 목록/상세와 비동기 요청을 준비한다."""
        super().__init__(parent)
        self.connected = False
        self.records: list[ContextRecord] = []
        self._title_loaded = False
        self.client = SearchClient(port, self)
        self.client.results_received.connect(self._show_results)
        self.client.search_failed.connect(self._show_error)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.keyword = QLineEdit()
        # QLineEdit는 UTF-16 단위로 센다. 질문에서 넘긴 이모지까지 보존하고 API별 길이는 제출할 때 확인한다.
        self.keyword.setMaxLength(2 * MAX_SEMANTIC_QUERY_LENGTH)
        self.keyword.setPlaceholderText("제목 키워드 또는 본문에서 찾을 내용")
        self.process_name = QLineEdit()
        self.process_name.setMaxLength(MAX_SEARCH_PROCESS)
        self.process_name.setPlaceholderText("예: chrome.exe, msedge.exe (선택)")
        form.addRow("검색어", self.keyword)
        form.addRow("프로그램", self.process_name)
        choices = QHBoxLayout()
        self.source = QComboBox()
        for label, value in (("전체 출처", "all"), ("웹", "web"), ("문서 전체", "document"),
                             ("PDF", "pdf"), ("DOCX", "docx")):
            self.source.addItem(label, value)
        self.order = QComboBox()
        self.order.addItem("최근 활성순", "recent")
        self.order.addItem("오래된 활성순", "oldest")
        choices.addWidget(self.source)
        choices.addWidget(self.order)
        form.addRow("출처 · 정렬", choices)
        self.period = QComboBox()
        self.period.addItems(["전체 기간", "오늘", "날짜 선택"])
        form.addRow("기간", self.period)
        self.dates = QWidget()
        dates_layout = QHBoxLayout(self.dates)
        dates_layout.setContentsMargins(0, 0, 0, 0)
        self.first_date = QDateEdit(QDate.currentDate())
        self.last_date = QDateEdit(QDate.currentDate())
        for editor in (self.first_date, self.last_date):
            editor.setCalendarPopup(True)
            editor.setDisplayFormat("yyyy-MM-dd")
        dates_layout.addWidget(self.first_date)
        dates_layout.addWidget(QLabel("~"))
        dates_layout.addWidget(self.last_date)
        self.dates.setEnabled(False)
        form.addRow("PC 현지 날짜", self.dates)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.button = QPushButton("제목 검색")
        self.find_title = QPushButton("제목에서 찾기")
        self.find_title.setToolTip("본문 없이 제목과 URL만 저장한 기록도 같은 조건으로 찾습니다.")
        self.find_title.hide()
        self.cancel_button = QPushButton("취소")
        self.button.setEnabled(False)
        self.cancel_button.setEnabled(False)
        actions.addWidget(self.button)
        actions.addWidget(self.find_title)
        actions.addWidget(self.cancel_button)
        layout.addLayout(actions)
        self.status = self._label("대기 — Backend 연결을 확인해 주세요.")
        self.record_results = QWidget()
        result_layout = QVBoxLayout(self.record_results)
        result_layout.setContentsMargins(0, 0, 0, 0)
        status_row = QHBoxLayout()
        status_row.addWidget(self.status, 1)
        self.find_body = QPushButton("저장된 본문에서 찾기")
        self.find_body.setToolTip("같은 검색어와 조건으로 저장된 웹 페이지, PDF, DOCX 본문을 찾습니다.")
        self.find_body.hide()
        status_row.addWidget(self.find_body)
        result_layout.addLayout(status_row)
        self.applied = self._label("마지막 활성 시각 기준 · 최대 20건 · 적용된 검색 조건 없음")
        result_layout.addWidget(self.applied)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["제목", "출처", "프로그램", "마지막 활성·수집"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 130), (2, 100), (3, 115)):
            self.table.setColumnWidth(column, width)
        result_layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setTabChangesFocus(True)
        self.detail.setPlaceholderText("결과를 선택하면 전체 제목·출처·열람 시각을 확인할 수 있습니다.")
        self.detail.setMinimumHeight(95)
        self.detail.setMaximumHeight(130)
        result_layout.addWidget(self.detail)
        self.semantic = SemanticSearchWidget(port=port, results_only=True)
        self.results = OrderedTabs("search", {
            "records": (self.record_results, "작업 기록"),
            "semantic": (self.semantic, "관련 본문"),
        })
        layout.addWidget(self.results, 1)
        self.semantic_request = None
        self.results.page_changed.connect(self._load_semantic)
        # 탭 순서가 달라도 제출한 조건을 그대로 쓰고 이미 연 결과는 다시 요청하지 않는다.
        self.find_body.clicked.connect(lambda: self.results.setCurrentWidget(self.semantic))
        self.find_title.clicked.connect(self._find_title)
        self.semantic.client.results_received.connect(self._update_cancel)
        self.semantic.client.results_failed.connect(self._update_cancel)
        self.button.clicked.connect(self.search)
        self.cancel_button.clicked.connect(self.cancel)
        self.keyword.returnPressed.connect(self.search)
        self.process_name.returnPressed.connect(self.search)
        self.keyword.textChanged.connect(self._filters_changed)
        self.process_name.textChanged.connect(self._filters_changed)
        self.source.currentIndexChanged.connect(self._filters_changed)
        self.order.currentIndexChanged.connect(self._filters_changed)
        self.period.currentIndexChanged.connect(self._period_changed)
        self.first_date.dateChanged.connect(self._filters_changed)
        self.last_date.dateChanged.connect(self._filters_changed)
        self.table.itemSelectionChanged.connect(self._show_selection)
        self.table.cellDoubleClicked.connect(self._open_record)
        self.semantic.table.cellDoubleClicked.connect(self._open_body)
        for table in (self.table, self.semantic.table):
            table.setToolTip("결과를 더블클릭하면 상세 정보를 볼 수 있습니다.")

    @staticmethod
    def _label(text: str) -> QLabel:
        """긴 검색어·오류를 일반 텍스트로 줄바꿈하여 고정 창 너비를 유지한다."""
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def _load_semantic(self, *_args) -> None:
        """관련 본문을 볼 때만 모델을 호출하고 제출 당시의 조건을 사용한다."""
        body_tab = self.results.currentWidget() is self.semantic
        self.button.setText("본문 검색" if body_tab else "제목 검색")
        self.find_title.setVisible(body_tab)
        if body_tab and self.semantic_request is not None:
            request, self.semantic_request = self.semantic_request, None
            self.semantic.submit(request)
        self._update_cancel()

    def _find_title(self) -> None:
        """같은 조건의 제목 결과가 있으면 복원하고 본문만 조회한 경우에만 제목 검색을 요청한다."""
        self.results.setCurrentWidget(self.record_results)
        if not self._title_loaded:
            self.search()

    def _update_cancel(self, *_args) -> None:
        """두 검색 중 하나라도 응답 대기 중이면 취소할 수 있다."""
        pending = self.client.reply is not None or self.semantic.client.reply is not None
        self.cancel_button.setEnabled(pending)
        self.button.setEnabled(self.connected and not pending)
        self.find_title.setEnabled(self.button.isEnabled() and
                                   0 < len(self.keyword.text().strip()) <= MAX_SEARCH_KEYWORD)

    def _reset_semantic(self):
        """검색 조건이 바뀌면 이전 본문 결과와 보류 중인 요청을 함께 버린다."""
        self.semantic_request = None
        self.semantic.set_connected(self.connected)
        self.semantic.status.setText("저장된 본문에서 의미가 비슷한 내용을 찾습니다.")

    def _period_changed(self, index: int) -> None:
        """날짜 선택일 때만 날짜 입력을 열고 기존 검색 상태를 지운다."""
        self.dates.setEnabled(index == 2)
        self._filters_changed()

    def _filters_changed(self, *_args) -> None:
        """입력 중 새 조건 아래 옛 결과가 남지 않게 요청·목록·상세를 함께 비운다."""
        self.client.close()
        self._reset_semantic()
        self._clear_results()
        self.status.setText("조건 변경됨 — 제목 검색을 눌러 주세요." if self.connected
                            else "대기 — Backend 연결을 확인해 주세요.")
        self._update_cancel()

    def set_connected(self, connected: bool) -> None:
        """재연결에서도 입력 초안은 유지하며 이전 서버의 검색 결과를 폐기한다."""
        for dialog in self.findChildren(QDialog, options=Qt.FindChildOption.FindDirectChildrenOnly):
            dialog.close()
        self.connected = connected
        self._filters_changed()

    def _request(self, *, filters_only: bool = False) -> SearchRequest:
        """날짜 프리셋을 명시적 시간 경계로 바꾸고 공통 입력 검증을 적용한다."""
        first = before = None
        if self.period.currentIndex() == 1:
            today = date.today()
            first, before = local_date_range(today, today)
        elif self.period.currentIndex() == 2:
            first, before = local_date_range(
                self.first_date.date().toPython(), self.last_date.date().toPython())
        keyword = "" if filters_only else self.keyword.text().strip()
        if len(keyword) > MAX_SEARCH_KEYWORD:
            raise ValueError(f"제목은 {MAX_SEARCH_KEYWORD}자까지 검색할 수 있습니다. 관련 본문 탭에서 검색해 주세요.")
        raw = asdict(SearchRequest(
            keyword, self.process_name.text(), self.source.currentData(),
            first, before, self.order.currentData()))
        return read_search_request(raw)

    def search_body(self) -> None:
        """AI 질문 전체를 제목 검색 URL에 넣지 않고 저장된 본문만 조회한다."""
        query = self.keyword.text().strip()
        self._filters_changed()
        self.results.setCurrentWidget(self.semantic)
        if not self.connected:
            self.semantic.status.setText("서버에 연결한 뒤 다시 검색해 주세요.")
            return
        try:
            filters = self._request(filters_only=True)
            if not query or len(query) > MAX_SEMANTIC_QUERY_LENGTH or any(
                ord(ch) < 32 or ord(ch) == 127 for ch in query
            ):
                raise ValueError(f"본문 검색어를 1~{MAX_SEMANTIC_QUERY_LENGTH}자로 입력해 주세요.")
        except ValueError as error:
            self.semantic.status.setText(str(error))
            return
        self.status.setText("작업 기록을 찾으려면 제목 검색을 누르세요.")
        self.semantic_request = SemanticSearchInput(
            query, filters.process_name, filters.source_type, filters.active_from, filters.active_before,
        )
        self._load_semantic()

    def search(self) -> None:
        """중복 요청을 막고 제출한 조건을 고정한 뒤 Backend 결과를 기다린다."""
        if not self.connected or self.client.reply is not None or self.semantic.client.reply is not None:
            return
        if self.results.currentWidget() is self.semantic:
            self.search_body()
            return
        try:
            request = self._request()
        except ValueError as error:
            self._reset_semantic()
            self.results.setCurrentWidget(self.record_results)
            self._clear_results()
            self.status.setText(str(error))
            return
        self._reset_semantic()
        self._clear_results()
        self.status.setText("검색 중 — 조건에 맞는 작업 기록을 확인하고 있습니다.")
        self.button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.client.search(request)
        if request.keyword:
            self.semantic_request = SemanticSearchInput(request.keyword, request.process_name, request.source_type,
                                                       request.active_from, request.active_before)
            self._load_semantic()
        else:
            self.results.setCurrentWidget(self.record_results)

    def cancel(self) -> None:
        """사용자 취소를 오류나 정상 빈 결과로 처리하지 않는다."""
        self.client.close()
        self._reset_semantic()
        self._clear_results()
        self.status.setText("검색을 취소했습니다.")
        self.semantic.status.setText("검색을 취소했습니다.")
        self._update_cancel()

    def _clear_results(self) -> None:
        """목록과 상세를 같이 지워 서로 다른 검색 결과가 섞이지 않게 한다."""
        self.records = []
        self._title_loaded = False
        self.table.setRowCount(0)
        self.detail.clear()
        self.find_body.hide()
        self.applied.setText("마지막 활성 시각 기준 · 최대 20건 · 적용된 검색 조건 없음")

    @staticmethod
    def _source(record: ContextRecord) -> tuple[str, str]:
        """서버가 준 출처만 표시하며 창 제목에서 URL이나 파일 경로를 추정하지 않는다."""
        title = record.window_title or "(제목 없음)"
        sources = []
        if record.original_file_path:
            sources.append(f"원본 파일 · {record.original_file_path}")
        if record.document and record.document.file_path != record.original_file_path:
            sources.append(f"{record.document.file_type.upper()} · {record.document.file_path}")
        if record.browser:
            title = record.browser.page_title or title
            sources.append(f"웹 · {record.browser.url or '(URL 없음)'}")
        return title, "\n".join(sources) or "연결 자료 미제공"

    def _show_results(self, results: SearchResults) -> None:
        """서버가 확인한 조건을 표시하고 결과 순서를 그대로 유지한다."""
        self.records = results.records
        self._title_loaded = True
        self.table.setRowCount(len(self.records))
        for row, record in enumerate(self.records):
            title, source = self._source(record)
            values = (title, source.replace("\n", "  /  "), record.application,
                      format_timestamp(record.last_active_at))
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(source if column == 1 else value)
                self.table.setItem(row, column, item)
        query = results.request
        period = ("전체 기간" if query.active_from is None else
                  f"{format_timestamp(query.active_from)} 이상 · "
                  f"{format_timestamp(query.active_before)} 미만")
        self.applied.setText(
            f"확인된 조건 · 제목: {query.keyword or '전체'} · 프로그램: {query.process_name or '전체'}"
            f" · {self.source.currentText()} · {period} · {self.order.currentText()}")
        self.status.setText(
            f"검색 결과 {len(self.records)}건" + (" · 더 많은 기록이 있습니다. 조건을 좁혀 주세요."
                                         if results.has_more else "")
            if self.records else "제목에 맞는 기록이 없습니다." if query.keyword else "조건에 맞는 기록이 없습니다.")
        self.find_body.setVisible(bool(query.keyword and not self.records))
        self._update_cancel()
        if self.records:
            self.table.selectRow(0)

    def _show_selection(self) -> None:
        """선택 기록의 전체 제목·출처·열람 시각과 작업 정보를 일반 텍스트로 보여준다."""
        row = self.table.currentRow()
        if not 0 <= row < len(self.records):
            self.detail.clear()
            return
        self.detail.setPlainText(self._record_text(self.records[row]))

    def _record_text(self, record: ContextRecord) -> str:
        """선택 미리보기와 독립 웹 출처의 읽기 전용 상세에 같은 원문을 표시한다."""
        title, source = self._source(record)
        # 구형 검색 응답의 web-ID는 웹 출처 번호이며 시각 역시 수집 시각이다.
        if record.browser and record.id.startswith("web-") and record.id[4:].isdecimal():
            timing = f"수집 시각: {format_timestamp(record.last_active_at)}"
            identifier = f"웹 출처 ID: {record.id}"
        else:
            timing = (f"열람 시작: {format_timestamp(record.started_at)}\n"
                      f"마지막 활성: {format_timestamp(record.last_active_at)}\n"
                      f"활성 시간: {format_duration(record.active_duration_ms)}")
            identifier = f"기록 ID: {record.id}"
        return (
            f"제목: {title}\n{source}\n프로그램: {record.application} · {record.process_name}\n"
            f"{timing}\n창 제목: {record.window_title or '(제목 없음)'}\n{identifier}")

    def _open_record(self, row: int, _column: int) -> None:
        """제목 검색 결과가 가리키는 작업을 최근 기록과 동일한 상세 창으로 연다."""
        if not self.connected or not 0 <= row < len(self.records):
            return
        record = self.records[row]
        if not valid_record_id(record.id):
            self._open_source(self._record_text(record))
            return
        RecordDetailsDialog.for_record(self.client.port, record, self).open()

    def _open_body(self, row: int, _column: int) -> None:
        """본문 조각 자체의 번호 대신 연결이 확인된 작업의 ID로만 자료를 조회한다."""
        chunk = self.semantic.chunk_at(row)
        if not self.connected or chunk is None:
            return
        if not valid_record_id(chunk.context_id):
            self._open_source(chunk_detail(chunk))
            return
        source = chunk.source
        dialog = RecordDetailsDialog(
            self.client.port, chunk.context_id, chunk_detail(chunk), self,
            original_path=source.original_file_path, browser=source.browser, document=source.document,
        )
        dialog.open()

    def _open_source(self, text: str) -> None:
        """연결 작업이 없는 웹 출처도 별도 조회 없이 선택한 자료를 크게 읽고 복사할 수 있다."""
        dialog = QDialog(self)
        dialog.setWindowTitle("강써치 — 검색 결과 상세")
        dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        layout.addWidget(self._label("연결된 작업이 없어 저장된 출처 정보만 표시합니다."))
        info = QPlainTextEdit()
        info.setReadOnly(True)
        info.setPlainText(text)
        layout.addWidget(info)
        fit_window(dialog, QSize(780, 600))
        dialog.open()

    def _show_error(self, message: str) -> None:
        """실패한 검색의 이전 결과를 지우고 같은 입력으로 수동 재검색을 허용한다."""
        self._clear_results()
        self.status.setText(message)
        self._update_cancel()

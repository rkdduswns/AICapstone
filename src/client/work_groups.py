"""저장한 작업 메타데이터로 추천을 보여주고 사용자가 선택한 묶음만 저장한다."""

import json
import re
from collections import defaultdict
from pathlib import PureWindowsPath

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from client.json_request import JsonRequest
from client.time_values import format_timestamp


def suggestion_key(row):
    """같은 원본을 우선하고 경로가 없으면 같은 앱의 제목에서 끝 버전 번호만 제외한다."""
    if row["original_file_path"]:
        path = PureWindowsPath(row["original_file_path"])
        return ("file", str(path).casefold()), f"같은 파일 · {path.name}"
    title = " ".join(row["window_title"].split())
    # 편집기 이름처럼 공통인 부분만 같아서 서로 다른 문서가 묶이는 일을 피한다.
    stem, sep, app_suffix = title.rpartition(" - ")
    name = stem if sep else title
    name = re.sub(r"[\s_-]+v\d+(?:\.\d+)*$", "", name, flags=re.IGNORECASE).strip()
    if len(name) < 2 or name.casefold() == row["application"].casefold() or "[redacted]" in title.casefold():
        return ("record", row["id"]), ""
    return ("title", row["process_name"].casefold(), name.casefold(), (app_suffix.casefold() if sep else "")), f"비슷한 제목 · {name}"


class WorkGroupsDialog(QDialog):
    """시간순 세션을 수정하지 않고 여러 세션의 작업을 모아 정리한다."""

    def __init__(self, port, parent):
        super().__init__(parent)
        self.setWindowTitle("작업 묶음")
        self.resize(670, 480)
        self.rows = {}
        self.before = None
        self.pending = {}
        self.reader = JsonRequest(port, self)
        self.writer = JsonRequest(port, self)
        self.reader.received.connect(self._loaded)
        self.writer.received.connect(self._saved)
        self.reader.failed.connect(self._failed)
        self.writer.failed.connect(self._failed)
        layout = QVBoxLayout(self)
        self.notice = QLabel("작업 또는 묶음을 Ctrl·Shift로 여러 개 선택할 수 있습니다.")
        layout.addWidget(self.notice)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["작업 묶음 / 창 제목", "프로그램", "시작 시각"])
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setColumnWidth(0, 335)
        layout.addWidget(self.tree)
        buttons = QHBoxLayout()
        self.merge = QPushButton("선택 작업 묶기")
        self.split = QPushButton("묶음에서 풀기")
        self.more = QPushButton("이전 작업 더 보기")
        self.reload = QPushButton("새로고침")
        for button in (self.merge, self.split, self.more, self.reload):
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.tree.itemSelectionChanged.connect(self._controls)
        self.merge.clicked.connect(lambda: self._edit(True))
        self.split.clicked.connect(lambda: self._edit(False))
        self.more.clicked.connect(lambda: self._load(False))
        self.reload.clicked.connect(lambda: self._load(True))
        self._load(True)

    def _load(self, reset):
        """새로고침은 최근 작업부터, 더 보기는 마지막 페이지 다음부터 조회한다."""
        if reset:
            self.rows.clear()
            self.tree.clear()
            self.before = None
        self.reader.get("/work-groups" if reset else f"/work-groups?before={self.before}")
        self._controls()

    def _loaded(self, payload):
        """페이지 간 중복 ID는 한 번만 표시하고 모든 열린 페이지의 추천을 다시 계산한다."""
        try:
            data = json.loads(payload)
            incoming = {row["id"]: row for row in data["records"]}
            self.before = data["before"]
            self.rows.update(incoming)
            self._render()
        except (ValueError, TypeError, KeyError):
            self._failed()

    def _render(self):
        """수동 묶음을 먼저, 추천 묶음을 다음에 표시하고 개별 작업은 별도로 둔다."""
        self.tree.clear()
        buckets = defaultdict(list)
        labels = {}
        singles = []
        ordered = sorted(self.rows.values(), key=lambda r: r["id"], reverse=True)
        for row in ordered:
            manual = row["work_group"]
            if manual == "":
                singles.append(row)
                continue
            if manual:
                key, label = ("manual", manual), "내 묶음 · " + row["window_title"]
            else:
                key, label = suggestion_key(row)
            buckets[key].append(row)
            labels.setdefault(key, label)
        for key in sorted(buckets, key=lambda k: k[0] != "manual"):
            rows = buckets[key]
            if len(rows) == 1:
                singles.extend(rows)
                continue
            prefix = "" if key[0] == "manual" else "추천 · "
            parent = QTreeWidgetItem(self.tree, [f"{prefix}{labels[key]} ({len(rows)})"])
            for row in rows:
                self._add_record(parent, row)
        for row in sorted(singles, key=lambda r: r["id"], reverse=True):
            self._add_record(self.tree, row)
        self.notice.setText(f"작업 {len(self.rows)}건 · Ctrl 또는 Shift로 여러 작업이나 묶음을 선택하세요.")
        self._controls()

    @staticmethod
    def _add_record(parent, row):
        """파일 경로는 툴팁으로 제공하고 변경 요청에는 실제 작업 ID를 사용한다."""
        item = QTreeWidgetItem(parent, [row["window_title"] or "(제목 없음)", row["application"],
                                        format_timestamp(row["started_at"])])
        item.setData(0, Qt.ItemDataRole.UserRole, row["id"])
        item.setToolTip(0, row["original_file_path"] or row["window_title"])

    def _selection(self):
        """선택한 묶음은 보이는 자식 전체로 확장하고 중복 선택을 제거한다."""
        ids = set()
        grouped = False
        for node in self.tree.selectedItems():
            items = [node.child(i) for i in range(node.childCount())] or [node]
            grouped |= bool(node.childCount()) or node.parent() is not None
            ids.update(item.data(0, Qt.ItemDataRole.UserRole) for item in items)
        return ids, grouped

    def _controls(self):
        """조회·저장 중에는 중복 변경을 막고 유효한 선택에만 동작을 허용한다."""
        idle = self.writer.reply is None and self.reader.reply is None
        ids, grouped = self._selection()
        self.merge.setEnabled(idle and len(ids) >= 2)
        self.split.setEnabled(idle and grouped)
        self.more.setEnabled(idle and self.before is not None)
        self.reload.setEnabled(idle)

    def _edit(self, combine):
        """사용자가 확인한 현재 멤버십과 선택만 전송한다."""
        ids, _ = self._selection()
        self.pending = {i: self.rows[i]["work_group"] for i in ids}
        self.writer.put("/work-groups", json.dumps({"members": self.pending, "combine": combine}).encode())
        self._controls()

    def _saved(self, payload):
        """저장이 끝난 후 같은 페이지에서 묶음 변경 결과를 바로 표시한다."""
        try:
            key = json.loads(payload)["work_group"]
            if not isinstance(key, str):
                raise ValueError
            for record_id in self.pending:
                self.rows[record_id]["work_group"] = key
            self._render()
        except (ValueError, TypeError, KeyError):
            self._failed()

    def _failed(self, *_):
        """충돌이나 연결 실패는 성공으로 처리하지 않고 재조회할 수 있게 한다."""
        self.notice.setText("작업 묶음을 확인하지 못했습니다. 새로고침해 주세요.")
        self._controls()

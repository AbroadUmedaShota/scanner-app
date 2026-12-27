"""Paged local history. Only a selected run goes through full image verification."""
from html import escape
import json

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QHBoxLayout, QSizePolicy, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

import storage
from gui_scope import RUN, guard_run
from gui_tasks import Task
from gui_theme import button, card, icon, label, set_kind
from scan_plan import MAX_FACES, plan_from

_PAGE_SIZE = 8
_ID_KEYS = ("project", "box", "book", "bundle")
HISTORY_WARNING = "照合できない記録があります。再取込前に保存先と原稿を確認してください。"
NO_MATCH = "同じ束の記録なし"


def _runs():
    root = storage._root_path()
    if not root.exists():
        return [], False
    visible = []
    rejected = False
    for folder in root.iterdir():
        if RUN.fullmatch(folder.name):
            try:
                guard_run(folder)
                visible.append(folder)
            except ValueError:
                # Warn about incomplete coverage without retaining any rejected identity.
                rejected = True
    return sorted(visible, key=lambda p: p.name.partition("_")[2], reverse=True), rejected


def _metadata(folder, name):
    try:
        guard_run(folder)
        path = folder / name
        if storage._regular(path) <= (4 * 1024**2 if name == "run.json" else 4096):
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _fields(folder):
    job = _metadata(folder, "job.json")
    fields = job.get("fields")
    if (job.get("run") == folder.name and isinstance(fields, dict)
            and all(isinstance(fields.get(key), str) and 0 < len(fields[key]) <= 64
                    for key in (*_ID_KEYS, "operator"))):
        return fields
    return {}


def _summary(folder, run=None):
    if run is None:
        run = _metadata(folder, "run.json")
    if run.get("directory") != folder.name:
        if not run and not _metadata(folder, "start.json"):
            return "開始記録なし"
        return "集計なし・要確認"
    if run.get("source_closed_ok") is not True:
        return "終了不明"
    if run.get("raw_complete") is not True:
        return "原画未確定"
    if run.get("transfer_and_write_complete") is not True:
        return "補正未確定"
    if run.get("report_saved") is not True or run.get("review_required") is not False:
        return "要確認"
    return "保存記録あり"


def _counts(folder, run):
    """Keep a requested sheet count distinct from receipts, even on interruption."""
    if run.get("directory") != folder.name:
        run = {}
    record = run or _metadata(folder, "start.json") or _metadata(folder, "job.json")
    if not record or not run and record.get("run") != folder.name:
        return "不明"
    try:
        sheets = plan_from(record)
    except ValueError:
        return "条件不明"
    plan = "すべて" if sheets is None else f"{sheets} 枚指定"
    faces = run.get("faces")
    received = f"{len(faces)} 面受信" if isinstance(faces, list) and len(faces) <= MAX_FACES else "受信不明"
    return f"{plan}\n{received}"


def _date(folder):
    _, day, time, _ = folder.name.split("_")
    return f"{day[:4]}/{day[4:6]}/{day[6:]}  {time[:2]}:{time[2:4]}:{time[4:]}"


def duplicate(fields, *, skip_run=None):
    """Find the latest acquisition, excluding only the caller's own reservation."""
    unknown = 0
    reservations = []
    runs, rejected = _runs()
    for folder in runs:
        if folder.name == skip_run or folder.name.startswith("replay_"):
            continue
        previous = _fields(folder)
        if not previous:
            unknown += 1
        elif all(previous[k].casefold() == fields[k].casefold() for k in _ID_KEYS):
            summary = _summary(folder)
            if summary == "開始記録なし":
                reservations.append(folder)
                continue
            text = f"同じ束　{_date(folder)}　{summary}（未照合）"
            if reservations:
                text += f"\nこの後に開始記録のない予約が {len(reservations)} 件あります。"
            return folder.name, text + ("\n" + HISTORY_WARNING if rejected else "")
    if reservations:
        latest = reservations[0]
        text = f"同じ束　{_date(latest)}　開始記録なし（{len(reservations)}件）"
        return latest.name, text + ("\n" + HISTORY_WARNING if rejected else "")
    if rejected:
        return "", HISTORY_WARNING
    return "", (NO_MATCH if not unknown else f"一致なし・識別情報のない記録が {unknown} 件あります")


def history_page(index, *, include_warning=False):
    runs, rejected = _runs()
    index = min(index, max(0, (len(runs) - 1) // _PAGE_SIZE))
    rows = []
    for folder in runs[index * _PAGE_SIZE:(index + 1) * _PAGE_SIZE]:
        fields = _fields(folder)
        run = _metadata(folder, "run.json")
        source = {"sim": "デモ", "scan": "実機", "replay": "再補正"}[folder.name.split("_")[0]]
        identity = " / ".join(fields.get(key, "—") for key in _ID_KEYS[1:])
        rows.append((folder.name, _date(folder), source, fields.get("project", "—"),
                     identity, fields.get("operator", "—"), _counts(folder, run), _summary(folder, run)))
    page = rows, index, len(runs)
    return (*page, HISTORY_WARNING if rejected else "") if include_warning else page


class HistoryPage(QWidget):
    openRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("historyPage")
        self.task = None
        self.index = 0
        self.ids = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 8, 18, 10)
        layout.setSpacing(7)
        self.setStyleSheet("""
            #historyPage QFrame[kind="card"] { border: 1px solid #D8DFE8; border-radius: 7px; }
            #historyPage QTableWidget::item { padding-left: 4px; border-bottom: 1px solid #E8ECF2; }
            #historyPage QTableWidget::item:selected { background: #E5EFFF; color: #134BC6; }
            #historyPage QHeaderView::section { border-bottom: 1px solid #D8DFE8; color: #526175; }
        """)
        head = QHBoxLayout()
        head.addWidget(label("実行履歴", "heading"))
        self.count = label("", "muted")
        head.addSpacing(8)
        head.addWidget(self.count)
        head.addStretch()
        self.refresh = button("更新", "ghost")
        self.refresh.setObjectName("historyRefresh")
        self.refresh.setIcon(icon("refresh"))
        self.refresh.clicked.connect(lambda: self.load(0))
        head.addWidget(self.refresh)
        layout.addLayout(head)
        body = card()
        inside = QVBoxLayout(body)
        inside.setContentsMargins(12, 10, 12, 10)
        inside.setSpacing(10)
        self.notice = label("保存時の集計を表示しています。実行を開くと、画像と記録を照合します。", "muted")
        self.notice.setWordWrap(True)
        inside.addWidget(self.notice)
        self.table = QTableWidget(0, 7)
        self.table.setObjectName("historyTable")
        # Keep the action row on screen at compact heights. Additional runs
        # scroll inside the list, leaving the open and page buttons accessible.
        self.table.setMinimumHeight(126)
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setHorizontalHeaderLabels(["実行日時  ↓", "種類", "案件コード", "箱 / 冊子 / 束", "担当",
                                              "条件 / 受信", "保存時（未照合）"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(49)
        self.table.setWordWrap(False)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(64)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        for i, width in enumerate((158, 64, 150, 120, 112, 106, 126)):
            self.table.setColumnWidth(i, width)
            if i in (2, 3, 4):
                header.setSectionResizeMode(i, QHeaderView.ResizeMode.Stretch)
        self.table.cellActivated.connect(lambda *_: self._open())
        self.table.itemSelectionChanged.connect(self._selected)
        inside.addWidget(self.table, 1)
        controls = QHBoxLayout()
        self.previous = button("前へ")
        self.previous.setIcon(icon("left"))
        self.previous.setObjectName("historyPrevious")
        self.previous.clicked.connect(lambda: self.load(self.index - 1))
        self.next = button("次へ")
        self.next.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.next.setIcon(icon("right"))
        self.next.setObjectName("historyNext")
        self.next.clicked.connect(lambda: self.load(self.index + 1))
        controls.addWidget(self.previous)
        controls.addWidget(self.next)
        controls.addStretch()
        self.open = button("画像と記録を確認", "primary")
        self.open.setEnabled(False)
        self.open.setObjectName("historyOpen")
        self.open.setIcon(icon("eye", "white"))
        self.open.clicked.connect(self._open)
        controls.addWidget(self.open)
        inside.addLayout(controls)
        layout.addWidget(body, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Leave a full, typical box/book/bundle identity visible on a small screen.
        compact = self.width() < 940
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.Fixed if compact else QHeaderView.Stretch)
        if compact:
            self.table.setColumnWidth(3, 120)

    def _selected(self):
        self.open.setEnabled(self.task is None and 0 <= self.table.currentRow() < len(self.ids))

    def _open(self):
        if self.open.isEnabled():
            self.openRequested.emit(self.ids[self.table.currentRow()])

    def load(self, index=0):
        if self.task is not None:
            return
        self.ids = []
        self.table.setRowCount(0)
        set_kind(self.notice, "muted")
        self.notice.setText("実行記録を読み込んでいます…")
        self.count.clear()
        for control in (self.refresh, self.previous, self.next, self.open):
            control.setEnabled(False)
        self.task = Task(self, lambda _: history_page(max(0, index), include_warning=True), self._loaded)
        self.task.start()

    def _loaded(self):
        task, self.task = self.task, None
        self.refresh.setEnabled(True)
        if task.error:
            self.notice.setText("履歴を読み込めません。保存先とアクセス権を確認してから更新してください。")
            return
        rows, self.index, total, warning = task.result
        set_kind(self.notice, "warning" if warning else "muted")
        self.notice.setText(warning or ("実行を開くと画像と記録を照合します。中断した束は、再給紙の前に保存状態を確認してください。"
                                        if rows else "実行履歴はまだありません。"))
        self.ids = [row[0] for row in rows]
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for col, value in enumerate(row[1:]):
                item = QTableWidgetItem(value)
                item.setToolTip(row[0] if col == 0 else f"<span>{escape(value)}</span>")
                self.table.setItem(r, col, item)
        offset = self.index * _PAGE_SIZE
        count = f"{offset + 1}–{offset + len(rows)} / {total} 件" if total else "0 件"
        self.count.setText("表示可能な履歴　" + count if warning else count)
        self.previous.setEnabled(self.index > 0)
        self.next.setEnabled(offset + len(rows) < total)
        if rows:
            self.table.selectRow(0)
        self._selected()

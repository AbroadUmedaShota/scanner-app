"""Preparation and local preflight for one fixed 20-sheet batch."""
from html import escape
import os
from pathlib import Path
import unicodedata

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtSvgWidgets import QSvgWidget
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QSizePolicy, QVBoxLayout, QWidget)

import gui_ops
from gui_history import HISTORY_WARNING, duplicate
from gui_tasks import Task
from gui_theme import button, card, icon, label, set_kind

# Original vector illustration, kept inline so the GUI has no external asset dependency.
_SCANNER = b"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 144">
<ellipse cx="149" cy="124" rx="120" ry="13" fill="#DBE8FA"/>
<path d="M62 90L76 37Q77 32 83 32H213Q220 32 222 39L236 90Z" fill="#9BB9DD"/>
<path d="M84 56L92 22Q93 18 98 18H201Q207 18 208 22L216 56" fill="#BBD1EA"/>
<path d="M108 71L98 8H200L190 71Z" fill="#1559CC"/>
<path d="M112 68L105 4H193L186 68Z" fill="#4489F7"/>
<path d="M115 14H174M116 22H184M117 30H159" stroke="#B9DAFF" stroke-width="3" stroke-linecap="round"/>
<path d="M47 70L61 48Q64 44 70 44H228Q234 44 237 48L252 70V109Q252 117 244 117H55Q47 117 47 109Z" fill="#C0D3E9" stroke="#7195BF" stroke-width="1.6"/>
<path d="M48 69L63 48Q65 45 70 45H228Q232 45 235 48L251 69" fill="#F9FCFF"/>
<path d="M94 51H204L210 59H88Z" fill="#52749F"/>
<path d="M107 54L105 39H193L191 54Z" fill="#4489F7"/>
<rect x="47" y="65" width="205" height="43" rx="8" fill="white" stroke="#729BCB" stroke-width="1.6"/>
<path d="M68 108V85Q68 81 72 81H225Q230 81 230 85V108Z" fill="#7F9FC4"/>
<rect x="76" y="88" width="146" height="20" rx="4" fill="#28476F"/>
<path d="M93 99H207L221 127H79Z" fill="#A9C5E6" stroke="#7195BF" stroke-width="1.5"/>
<path d="M110 96H189L198 123H101Z" fill="#E7F1FF" stroke="#8EAED5"/>
<path d="M110 96H189L195 117H104Z" fill="white" stroke="#ACC7E6"/>
<path d="M118 104H181M117 110H161" stroke="#A6C9FF" stroke-width="2.3" stroke-linecap="round"/>
<rect x="206" y="70" width="18" height="6" rx="2" fill="#1559CC"/>
<circle cx="234" cy="73" r="3" fill="#139B80"/>
<path d="M62 73H82" stroke="#A8C1DE" stroke-width="3.5" stroke-linecap="round"/>
</svg>"""


def _heading(layout, text, name):
    row = QHBoxLayout()
    mark = label("")
    mark.setPixmap(icon(name, size=21).pixmap(21, 21))
    row.addWidget(mark)
    row.addWidget(label(text, "heading"))
    row.addStretch()
    layout.addLayout(row)
    return row


def _section(parent):
    widget = card()
    layout = QVBoxLayout(widget)
    parent.addWidget(widget)
    return layout


def _space(size):
    return f"{size / (1 << 30):,.1f} GiB" if type(size) is int and size >= 0 else "不明"


class _PathLabel(QLabel):
    def __init__(self):
        super().__init__()
        self.display = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def show_path(self, path):
        self.setToolTip(f"<span>{escape(path)}</span>")
        self.display = path
        if os.getenv("LOCALAPPDATA") and Path(path).is_relative_to(Path(os.environ["LOCALAPPDATA"])):
            self.display = str(Path("%LOCALAPPDATA%") / Path(path).relative_to(Path(os.environ["LOCALAPPDATA"])))
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.display, Qt.ElideMiddle, self.contentsRect().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class PreparePage(QWidget):
    startRequested = Signal(dict, str)
    openRequested = Signal(str)

    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.setObjectName("preparePage")
        self.mode = mode
        self.task = None
        self.prior = ""
        self.probe = {}
        self.edits = {}
        self.debounce = QTimer(self, singleShot=True, interval=200)
        self.debounce.timeout.connect(self.refresh)
        page = self.page = QVBoxLayout(self)
        self.heading = QWidget()
        heading = QHBoxLayout(self.heading)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(15)
        heading.addWidget(label("新規取込", "title"))
        if mode == "demo":
            heading.addWidget(label("合成原稿で取込から画像確認まで試せます。", "muted"))
        heading.addStretch()
        page.addWidget(self.heading)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        page.addLayout(self.columns)
        page.addStretch()
        left = self.left = QVBoxLayout()
        self.columns.addLayout(left, 3)
        self._work(left)
        self._storage(left)
        self._recipe()
        self.arrange(1200, 704)
        if mode == "demo":
            for key, value in zip(self.edits, ("DEMO-001", "担当A", "01", "001", "01")):
                self.edits[key].setText(value)

    def _work(self, left):
        layout = self.work = _section(left)
        _heading(layout, "作業情報", "work").addWidget(label("すべて必須", "muted"))
        grid = self.grid = QGridLayout()
        layout.addLayout(grid)
        for key, text, row, col, width in (("project", "案件コード", 0, 0, 2), ("operator", "担当者ID", 0, 2, 1),
                                           ("box", "箱", 2, 0, 1), ("book", "冊子", 2, 1, 1),
                                           ("bundle", "束", 2, 2, 1)):
            edit = self.edits[key] = QLineEdit()
            edit.setObjectName(key)
            edit.setMaxLength(64)
            edit.setAccessibleName(text)
            edit.textChanged.connect(self._edited)
            grid.addWidget(label(text, "field"), row, col, 1, width)
            grid.addWidget(edit, row + 1, col, 1, width)
        for col in range(3):
            grid.setColumnStretch(col, 1)
        row = QHBoxLayout()
        self.match = label("", "muted")
        self.match.setObjectName("duplicateStatus")
        self.match.setWordWrap(True)
        row.addWidget(self.match, 1)
        self.previous = button("前回を開く", "ghost")
        self.previous.setObjectName("duplicateOpen")
        self.previous.clicked.connect(lambda: self.openRequested.emit(self.prior))
        self.previous.hide()
        row.addWidget(self.previous)
        layout.addLayout(row)

    def _storage(self, left):
        layout = self.storage = _section(left)
        head = _heading(layout, "保存先", "folder")
        self.refresh_button = button("再確認", "ghost")
        self.refresh_button.setObjectName("storageRefresh")
        self.refresh_button.setIcon(icon("refresh"))
        self.refresh_button.clicked.connect(self.refresh)
        head.addWidget(self.refresh_button)
        self.path = _PathLabel()
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.path.setObjectName("storagePath")
        layout.addWidget(self.path)
        self.space = label("", "muted")
        self.space.setObjectName("storageSpace")
        layout.addWidget(self.space)
        self.storage_status = label("保存先を確認しています…", "badge")
        self.storage_status.setWordWrap(True)
        self.storage_status.setObjectName("storageStatus")
        layout.addWidget(self.storage_status)
        left.setStretch(0, 3)
        left.setStretch(1, 2)

    def _recipe(self):
        layout = self.recipe = _section(self.columns)
        self.columns.setStretch(1, 2)
        header = QHBoxLayout()
        header.addWidget(label("読取条件", "heading"))
        header.addStretch()
        header.addWidget(label("20枚固定", "badge"))
        layout.addLayout(header)
        scanner = self.scanner = QSvgWidget()
        scanner.load(_SCANNER)
        layout.addWidget(scanner, 0, Qt.AlignmentFlag.AlignCenter)
        recipe = self.settings = QGridLayout()
        recipe.setColumnStretch(1, 1)
        for i, (name, detail) in enumerate((
                ("機種", "fi-6400" + ("（想定）" if self.mode == "demo" else "")),
                ("原稿", "両面  20 枚  /  40 面"),
                ("画質", "300 dpi  /  24 bit カラー"),
                ("処理", "白紙保持・四辺検出・傾き補正"))):
            recipe.addWidget(label(name, "muted"), i, 0)
            recipe.addWidget(label(detail), i, 1)
        layout.addLayout(recipe)
        line = QFrame()
        line.setObjectName("divider")
        line.setFixedHeight(1)
        layout.addWidget(line)
        self.scenario = QComboBox()
        self.scenario.setAccessibleName("デモの内容")
        self.scenario.setObjectName("scenario")
        for title, key in (("標準  •  40面", "normal"), ("警告あり  •  3面", "warning"),
                           ("補正画像の欠落  •  1面", "missing_png"), ("途中で中断  •  29面", "interrupted")):
            self.scenario.addItem(title, key)
        if self.mode == "demo":
            choice = QHBoxLayout()
            choice.setSpacing(12)
            choice.addWidget(label("デモ内容", "field"))
            choice.addWidget(self.scenario, 1)
            layout.addLayout(choice)
        else:
            caution = label("実機で給紙します。余分な用紙を載せず、原稿と機器の状態を確認してください。", "warning")
            caution.setWordWrap(True)
            layout.addWidget(caution)
        self.start = button("デモを開始" if self.mode == "demo" else "実機取込の確認へ", "primary")
        self.start.setObjectName("startButton")
        self.start.setIcon(icon("play", "white"))
        self.start.setStyleSheet("font-size: 16px;")
        self.start.setEnabled(False)
        if self.mode == "live":
            self.start.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start.clicked.connect(self._start)
        layout.addWidget(self.start)

    def arrange(self, width, height):
        # Use window dimensions. A scroll area's page may be taller than its viewport.
        narrow, compact, short = width < 875, height < 640 or width < 970, height < 515
        self.columns.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.heading.setVisible(not short)
        self.page.setContentsMargins(*((12, 7, 12, 7) if short else (16, 10, 16, 10) if compact
                                      else (30, 22, 30, 20)))
        self.page.setSpacing(9 if compact else 18)
        self.columns.setSpacing(12 if compact else 20)
        self.left.setSpacing(10 if compact else 16)
        self.grid.setVerticalSpacing(4 if compact else 9)
        self.grid.setHorizontalSpacing(9 if compact else 14)
        self.settings.setVerticalSpacing(6 if compact else 10)
        self.settings.setHorizontalSpacing(10 if compact else 16)
        for layout in (self.work, self.storage, self.recipe):
            layout.setContentsMargins(*((14, 9, 14, 9) if compact else (24, 21, 24, 21)))
            layout.setSpacing(7 if compact else 15)
        self.scanner.setFixedSize(*((165, 79) if short else (193, 93) if compact else (274, 132)))
        self.start.setMinimumHeight(38 if compact else 44)

    def fields(self):
        return {key: edit.text().strip() for key, edit in self.edits.items()}

    def _edited(self):
        self.start.setEnabled(False)
        self.previous.hide()
        set_kind(self.match, "muted")
        self.match.setText("作業情報を確認しています…")
        self.debounce.start()

    def refresh(self):
        self.debounce.stop()
        self.start.setEnabled(False)
        self.previous.hide()
        self.prior = ""
        self.match.setText("作業情報を確認しています…")
        if self.task is not None:
            return
        self.refresh_button.setEnabled(False)
        mode = self.mode
        fields = self.fields()
        valid = all(value and not any(unicodedata.category(c).startswith("C") for c in value)
                    for value in fields.values())

        def inspect(_):
            probe = gui_ops.preflight(mode)
            match = duplicate(fields) if valid and probe.get("ok") else None
            return probe, match

        self._snapshot = fields
        self.task = Task(self, inspect, self._checked)
        self.task.start()

    def _checked(self):
        task, self.task = self.task, None
        if self._snapshot != self.fields():
            self.refresh()
            return
        self.refresh_button.setEnabled(True)
        self.probe, match = task.result or ({}, None)
        path = str(self.probe.get("path") or "保存先不明")
        self.path.show_path(path)
        free = self.probe.get("free") if self.probe.get("path") and "不明" not in self.probe.get("reason", "") else None
        self.space.setText(f"空き容量　{_space(free)}　　　必要容量　{_space(self.probe.get('required'))}")
        ok = self.probe.get("ok") is True
        set_kind(self.storage_status, "success" if ok else "danger")
        self.storage_status.setText("保存可能　実行ごとに別のフォルダーを作成します" if ok else
                                    self.probe.get("reason") or "確認できません。保存先とアクセス権を確認してください。")
        if match:
            self.prior, text = match
            self.match.setText(text)
            self.previous.setVisible(bool(self.prior))
        else:
            self.match.setText("すべての欄に有効な値を入力してください。" if ok else "重複候補は未確認です。")
        set_kind(self.match, "warning" if self.prior or self.match.text() == HISTORY_WARNING else "muted")
        self.start.setEnabled(ok and bool(match) and not self.debounce.isActive())

    def _start(self):
        if self.start.isEnabled() and self.fields() == self._snapshot:
            self.startRequested.emit(self.fields(), self.scenario.currentData())

"""Preparation and local preflight for one fixed 20-sheet batch."""
from html import escape
import os
from pathlib import Path
import unicodedata

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QSizePolicy, QVBoxLayout, QWidget)

import gui_ops
from gui_history import NO_MATCH, duplicate
from gui_tasks import Task
from gui_theme import ComboBox, button, card, icon, label, set_kind


def next_bundle(value):
    """Suggest only an unambiguous, representable decimal successor."""
    if not value.isascii() or not value.isdecimal() or len(value) > 64:
        return ""
    candidate = str(int(value) + 1).zfill(len(value))
    return candidate if len(candidate) <= 64 else ""


def _heading(layout, text, name):
    row = QHBoxLayout()
    mark = label("")
    mark.setPixmap(icon(name, size=21).pixmap(21, 21))
    row.addWidget(mark)
    row.addWidget(label(text, "heading"))
    row.addStretch()
    layout.addLayout(row)
    return row


def _divider():
    line = QFrame()
    line.setObjectName("divider")
    line.setFixedHeight(1)
    return line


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
        self._quick_path = None
        self.start_snapshot = None
        self._needs_refresh = False
        self.setStyleSheet("""
            #preparePage QFrame[kind="card"] { border-radius: 8px; border: 1px solid #D8DFE8; }
            #preparePage QLineEdit, #preparePage QComboBox { padding: 5px 9px; }
            #preparePage QPushButton[kind="ghost"] { padding: 4px 8px; }
            #preparePage QLabel[kind="title"] { color: #101C2C; font-size: 22px; }
            #preparePage QLabel[kind="field"] { color: #526175; }
            #preparePage QLabel[kind="success"] { color: #0C8055; background: transparent; padding: 0; }
        """)
        page = self.page = QVBoxLayout(self)
        page.addStretch(1)
        self.heading = QWidget()
        heading = QHBoxLayout(self.heading)
        heading.setContentsMargins(0, 0, 0, 0)
        heading.setSpacing(15)
        heading.addWidget(label("スキャンの準備", "title"))
        heading.addWidget(label("合成原稿を使います。スキャナーには接続しません。" if mode == "demo"
                                else "実機で給紙します。担当者が本体の前で操作してください。", "muted"))
        heading.addStretch()
        page.addWidget(self.heading)
        sheet = card()
        page.addWidget(sheet)
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight, sheet)
        self.columns.setContentsMargins(0, 0, 0, 0)
        self.columns.setSpacing(0)
        left = self.left = QVBoxLayout()
        left.setSpacing(0)
        self.columns.addLayout(left, 3)
        self._work(left)
        left.addWidget(_divider())
        self._storage(left)
        self.line = QFrame()
        self.line.setObjectName("divider")
        self.columns.addWidget(self.line)
        self._recipe()
        page.addStretch(2)
        self.arrange(1200, 704)
        if mode == "demo":
            for key, value in zip(self.edits, ("DEMO-001", "担当A", "01", "001", "001")):
                self.edits[key].setText(value)

    def _work(self, left):
        layout = self.work = QVBoxLayout()
        left.addLayout(layout)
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

        self.acknowledge = QCheckBox("前回の記録と原稿を確認しました")
        self.acknowledge.setObjectName("duplicateAcknowledged")
        self.acknowledge.hide()
        self.acknowledge.toggled.connect(self._enable_start)
        layout.addWidget(self.acknowledge)

    def _storage(self, left):
        layout = self.storage = QVBoxLayout()
        left.addLayout(layout)
        head = _heading(layout, "保存先", "folder")
        self.refresh_button = button("再確認", "ghost")
        self.refresh_button.setObjectName("storageRefresh")
        self.refresh_button.setIcon(icon("refresh"))
        self.refresh_button.clicked.connect(self._manual_refresh)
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

    def _recipe(self):
        layout = self.recipe = QVBoxLayout()
        self.columns.addLayout(layout, 2)
        _heading(layout, "読取条件", "tune").addWidget(label("20枚固定", "badge"))
        recipe = self.settings = QGridLayout()
        recipe.setColumnStretch(1, 1)
        for i, (name, detail) in enumerate((
                ("スキャナー", "fi-6400" + ("（想定）" if self.mode == "demo" else "")),
                ("原稿", "20 枚　両面  /  40 面"),
                ("画質", "300 dpi　24 bit カラー"),
                ("補正", "四辺検出・傾き補正"),
                ("保存", "原画と補正後の画像・白紙保持"))):
            recipe.addWidget(label(name, "muted"), i, 0)
            recipe.addWidget(label(detail), i, 1)
        layout.addLayout(recipe)
        layout.addStretch()
        layout.addWidget(_divider())
        self.scenario = ComboBox()
        self.scenario.setAccessibleName("デモの内容")
        self.scenario.setObjectName("scenario")
        if self.mode == "demo":
            for title, key in (("縦横混在・警告 3 面", "mixed"), ("標準・40 面", "normal"),
                               ("警告あり・3 面", "warning"), ("補正画像の欠落・1 面", "missing_png"),
                               ("途中で中断・29 面", "interrupted")):
                self.scenario.addItem(title, key)
            self.scenario.currentIndexChanged.connect(self._cancel_quick)
            choice = QHBoxLayout()
            choice.addWidget(label("デモ内容", "field"))
            choice.addWidget(self.scenario, 1)
            layout.addLayout(choice)
        else:
            self.scenario.addItem("実機", "normal")
            caution = label("原稿は20枚だけ載せてください。余分な用紙を取り除き、必ず本体の前で立ち会ってください。無人での給紙は禁止です。", "warning")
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
        narrow, compact, short = width < 780, height < 620 or width < 990, height < 520
        tiny = height < 430
        self.columns.setDirection(QBoxLayout.Direction.TopToBottom if narrow else QBoxLayout.Direction.LeftToRight)
        self.line.setMinimumSize(1, 1)
        self.line.setMaximumSize(16777215 if narrow else 1, 1 if narrow else 16777215)
        self.heading.setVisible(not short)
        self.page.setContentsMargins(*((10, 6, 10, 6) if short else (18, 12, 18, 12) if compact
                                      else (32, 24, 32, 24)))
        self.page.setSpacing(0 if tiny else 6 if compact else 16)
        self.grid.setVerticalSpacing(0 if tiny else 2 if compact else 6)
        self.grid.setHorizontalSpacing(10 if compact else 16)
        self.settings.setVerticalSpacing(7 if compact else 14)
        self.settings.setHorizontalSpacing(8 if tiny else 12 if compact else 20)
        for layout in (self.work, self.storage, self.recipe):
            layout.setContentsMargins(*((10, 4, 10, 4) if tiny else (14, 7, 14, 7) if short else (18, 12, 18, 12) if compact
                                        else (26, 20, 26, 20)))
            layout.setSpacing(3 if tiny else 5 if short else 9 if compact else 14)
        self.start.setMinimumHeight(38 if compact else 43)

    def fields(self):
        return {key: edit.text().strip() for key, edit in self.edits.items()}

    def _cancel_quick(self):
        self._quick_path = None

    def hideEvent(self, event):
        self._cancel_quick()
        super().hideEvent(event)

    def suggest(self, fields, quick_path=None, *, require_operator=False):
        # Carry forward only validated identities. Never truncate an unknown bundle
        # into a plausible successor or advance to a different project implicitly.
        try:
            values = gui_ops._identity(fields)
        except ValueError:
            values = dict.fromkeys(self.edits, "")
        values["bundle"] = next_bundle(values["bundle"])
        if require_operator:
            values["operator"] = ""
        self.edits["operator"].setPlaceholderText("要再入力" if require_operator else "")
        for key, edit in self.edits.items():
            edit.setText(values[key])
        self.refresh()
        if self.mode == "demo" and values["bundle"] and not self._needs_refresh:
            self._quick_path = quick_path
        focus = self.edits["operator" if require_operator else "bundle"]
        focus.setFocus()
        focus.selectAll()

    def _invalidate(self):
        self._cancel_quick()
        self.start_snapshot = None
        self.start.setEnabled(False)
        self.previous.hide()
        self.acknowledge.hide()
        self.acknowledge.setChecked(False)
        self.prior = ""
        set_kind(self.match, "muted")
        self.match.setText("作業情報を確認しています…")

    def _edited(self):
        if self._needs_refresh:
            return
        self._invalidate()
        self.debounce.start()

    def require_recheck(self):
        """A rejected start cannot be resumed by navigation or a delayed check."""
        self.debounce.stop()
        self._invalidate()
        self._needs_refresh = True
        self.probe = {}
        self.path.show_path("保存先未確認")
        self.space.clear()
        self.match.setText("開始を中止しました。給紙はしていません。")
        set_kind(self.match, "warning")
        self.storage_status.setText("条件が変わりました。前の履歴と保存先を確認し、「再確認」を押してください。")
        set_kind(self.storage_status, "warning")
        self.refresh_button.setFocus()

    def _manual_refresh(self):
        self._needs_refresh = False
        self.refresh()

    def refresh(self):
        if self._needs_refresh:
            return
        self.debounce.stop()
        self._invalidate()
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
        if self._needs_refresh:
            self.refresh_button.setEnabled(True)
            return
        if self._snapshot != self.fields():
            self.refresh()
            return
        self.refresh_button.setEnabled(True)
        self.probe, match = task.result or ({}, None)
        path = str(self.probe.get("path") or "保存先不明")
        self.path.show_path(path)
        free = self.probe.get("free") if self.probe.get("path") and "不明" not in self.probe.get("reason", "") else None
        self.space.setText(f"空き容量　{_space(free)}　　　必要容量　{_space(self.probe.get('required'))}")
        ok = self.probe.get("ok") is True and bool(self.probe.get("path"))
        set_kind(self.storage_status, "success" if ok else "danger")
        self.storage_status.setText("保存可能　実行ごとに別のフォルダーを作成します" if ok else
                                    self.probe.get("reason") or "確認できません。保存先とアクセス権を確認してください。")
        if match:
            self.prior, text = match
            self.match.setText(text)
            self.previous.setVisible(bool(self.prior))
        else:
            self.match.setText("すべての欄に有効な値を入力してください。" if ok else "重複候補は未確認です。")
        uncertain = bool(match and match != ("", NO_MATCH))
        set_kind(self.match, "warning" if uncertain else "muted")
        self.acknowledge.setVisible(uncertain)
        self.start_snapshot = (path, match) if ok and match else None
        self._enable_start()
        quick_path, self._quick_path = self._quick_path, None
        if (self.mode == "demo" and self.isVisible() and quick_path and quick_path == path
                and not uncertain and self.start.isEnabled()):
            self._start()

    def _enable_start(self):
        self.start.setEnabled(self.start_snapshot is not None and not self.debounce.isActive()
                              and (self.acknowledge.isHidden() or self.acknowledge.isChecked()))

    def _start(self):
        if self.start.isEnabled() and self.fields() == self._snapshot:
            self.startRequested.emit(self.fields(), self.scenario.currentData())

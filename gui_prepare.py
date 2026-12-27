"""Prepare one duplex batch and bind local preflight to the selected plan."""
from html import escape
import os
from pathlib import Path
import unicodedata

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QValidator
from PySide6.QtWidgets import (QBoxLayout, QButtonGroup, QCheckBox, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLineEdit, QSizePolicy, QSpinBox, QStyle, QStyleOptionSpinBox,
                               QVBoxLayout, QWidget)

import gui_ops
from gui_history import NO_MATCH, duplicate
from gui_tasks import Task
from gui_theme import ComboBox, button, card, icon, label, set_kind
from scan_plan import DEFAULT_SHEETS, MAX_SHEETS, target_faces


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


class _SheetCount(QSpinBox):
    def validate(self, text, pos):
        # Keep the whole draft editable. Rejecting an individual key would
        # silently turn "501" into 50, or "1.5" into 15.
        digits = text.removesuffix(self.suffix())
        if not (digits.isascii() and digits.isdecimal() and len(digits) <= len(str(self.maximum()))
                and self.minimum() <= int(digits) <= self.maximum()):
            return QValidator.Intermediate, text, pos
        return super().validate(text, pos)

    def event(self, event):
        # Qt otherwise restores the most recent valid prefix on Tab, when
        # changing pages or when switching to the feeder-empty option.
        if event.type() in (QEvent.FocusOut, QEvent.Hide, QEvent.Show) and not self.hasAcceptableInput():
            draft = self.text()
            handled = super().event(event)
            self.lineEdit().setText(draft)
            return handled
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not self.hasAcceptableInput():
            event.accept()
            return
        super().keyPressEvent(event)

    def stepBy(self, steps):
        if self.hasAcceptableInput():
            super().stepBy(steps)

    def wheelEvent(self, event):
        # Scrolling a short window must not silently change the next acquisition.
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        for sub, direction, bound in ((QStyle.SC_SpinBoxUp, -1, self.maximum()),
                                      (QStyle.SC_SpinBoxDown, 1, self.minimum())):
            rect = self.style().subControlRect(QStyle.CC_SpinBox, option, sub, self)
            painter.setPen(QPen(QColor("#52647B" if self.value() != bound else "#C9D5E4"), 1.6))
            middle = rect.center()
            painter.drawPolyline([middle + QPoint(x, y * direction) for x, y in ((-4, -2), (0, 2), (4, -2))])
        painter.end()


class PreparePage(QWidget):
    startRequested = Signal(dict, str)
    openRequested = Signal(str)
    planChanged = Signal()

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
            #preparePage QSpinBox { padding: 4px 6px; font-weight: 600; }
            #preparePage QSpinBox::up-button, #preparePage QSpinBox::down-button {
                border: none; width: 21px; background: transparent; }
            #preparePage QPushButton[plan="true"] { padding: 4px 7px; }
            #preparePage QPushButton[plan="true"]:checked {
                color: #134BC6; background: #E5EFFF; border-color: #87ADEB; }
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
        self.plan_badge = label("", "badge")
        _heading(layout, "読取条件", "tune").addWidget(self.plan_badge)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.plan_group = QButtonGroup(self)
        self.fixed_sheets = button("枚数指定")
        self.all_sheets = button("すべて")
        for item, name in ((self.fixed_sheets, "fixedSheets"), (self.all_sheets, "allSheets")):
            item.setObjectName(name)
            item.setProperty("plan", True)
            item.setCheckable(True)
            item.setFixedHeight(33)
            self.plan_group.addButton(item)
            row.addWidget(item, 1)
        self.fixed_sheets.setChecked(True)
        self.sheet_count = _SheetCount()
        self.sheet_count.setObjectName("sheetCount")
        self.sheet_count.setRange(1, MAX_SHEETS)
        self.sheet_count.setValue(DEFAULT_SHEETS)
        self.sheet_count.setSuffix(" 枚")
        self.sheet_count.setAlignment(Qt.AlignCenter)
        self.sheet_count.setFixedSize(88, 33)
        row.addWidget(self.sheet_count)
        layout.addLayout(row)
        self.plan_hint = label("", "muted" if self.mode == "demo" else "warning")
        self.plan_hint.setWordWrap(True)
        layout.addWidget(self.plan_hint)
        self.all_sheets.toggled.connect(self._plan_changed)
        self.sheet_count.valueChanged.connect(self._plan_changed)
        self._describe_plan()
        self.sheet_count.lineEdit().textChanged.connect(self._draft_changed)
        recipe = self.settings = QGridLayout()
        recipe.setColumnStretch(1, 1)
        for i, (name, detail) in enumerate((
                ("スキャナー", "fi-6400" + ("（想定）" if self.mode == "demo" else "")),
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
            for title, key in (("縦横混在・警告あり", "mixed"), ("標準", "normal"),
                               ("警告あり", "warning"), ("補正画像の欠落", "missing_png"),
                               ("途中で中断", "interrupted")):
                self.scenario.addItem(title, key)
            self.scenario.currentIndexChanged.connect(self._cancel_quick)
            choice = QHBoxLayout()
            choice.addWidget(label("デモ内容", "field"))
            choice.addWidget(self.scenario, 1)
            layout.addLayout(choice)
        else:
            self.scenario.addItem("実機", "normal")
        self.start = button("デモを開始" if self.mode == "demo" else "実機取込の確認へ", "primary")
        self.start.setObjectName("startButton")
        self.start.setIcon(icon("play", "white"))
        self.start.setStyleSheet("font-size: 16px;")
        self.start.setEnabled(False)
        if self.mode == "live":
            self.start.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.start.clicked.connect(self._start)
        layout.addWidget(self.start)

    def plan(self):
        count = self.sheet_count.value()
        if self.all_sheets.isChecked():
            return None, count if self.mode == "demo" else None
        return count, None

    def count_valid(self):
        return (self.mode == "live" and self.all_sheets.isChecked()) or self.sheet_count.hasAcceptableInput()

    def _draft_changed(self):
        # valueChanged does not fire on an invalid draft or on correcting
        # it back to the same number.
        if not self.count_valid() or not self._draft_valid:
            self._plan_changed()

    def _describe_plan(self):
        sheets, loaded = self.plan()
        self.sheet_count.setVisible(sheets is not None or loaded is not None)
        name = "デモでセットする枚数" if loaded is not None else "読み取る枚数"
        self.sheet_count.setAccessibleName(name)
        self.sheet_count.setToolTip(f"{name}（1～{MAX_SHEETS} 枚）")
        self._draft_valid = self.count_valid()
        set_kind(self.plan_badge, "badge" if self._draft_valid else "danger")
        if not self._draft_valid:
            self.plan_badge.setText("枚数を確認")
            self.plan_hint.setText(f"枚数は 1～{MAX_SHEETS} の整数で入力してください。")
            return
        if sheets is None:
            self.plan_badge.setText("両面・すべて")
            hint = f"給紙台が空になるまで（上限 {MAX_SHEETS} 枚）。"
            if loaded is not None:
                hint = f"合成 {loaded} 枚をセット。空になるまで（上限 {MAX_SHEETS} 枚）。"
        else:
            self.plan_badge.setText(f"両面  {target_faces(sheets)} 面")
            hint = f"1～{MAX_SHEETS} 枚を指定できます。"
            if self.mode == "live":
                hint = f"{sheets} 枚だけ載せてください。"
        if self.mode == "live":
            hint += "途中追加禁止。必ず立ち会い、停止は本体で。"
        self.plan_hint.setText(hint)

    def _plan_changed(self):
        self._describe_plan()
        if not self._needs_refresh:
            self.space.clear()
            self.storage_status.setText("保存に必要な容量を確認しています…" if self._draft_valid else
                                        "正しい枚数を入力すると保存先を確認します。")
            set_kind(self.storage_status, "badge")
        self._edited()
        self.planChanged.emit()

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
        self.settings.setVerticalSpacing(3 if tiny else 6 if compact else 11)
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
        if not self.count_valid():
            self.debounce.stop()
            self.match.setText("重複候補は未確認です。")
            return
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
        if not self.count_valid():
            return
        self._needs_refresh = False
        self.refresh()

    def refresh(self):
        if self._needs_refresh or not self.count_valid():
            return
        self.debounce.stop()
        self._invalidate()
        if self.task is not None:
            return
        self.refresh_button.setEnabled(False)
        mode = self.mode
        fields = self.fields()
        sheets, loaded = self.plan()
        valid = all(value and not any(unicodedata.category(c).startswith("C") for c in value)
                    for value in fields.values())

        def inspect(_):
            probe = gui_ops.preflight(mode, sheets=sheets)
            match = duplicate(fields) if valid and probe.get("ok") else None
            return probe, match

        self._snapshot = fields, sheets, loaded
        self.task = Task(self, inspect, self._checked)
        self.task.start()

    def _checked(self):
        task, self.task = self.task, None
        if self._needs_refresh or not self.count_valid():
            self.refresh_button.setEnabled(True)
            return
        if self._snapshot != (self.fields(), *self.plan()):
            self.refresh()
            return
        self.refresh_button.setEnabled(True)
        self.probe, match = task.result or ({}, None)
        path = str(self.probe.get("path") or "保存先不明")
        self.path.show_path(path)
        free = self.probe.get("free") if self.probe.get("path") and "不明" not in self.probe.get("reason", "") else None
        needed = "開始に必要" if self.plan()[0] is None else "必要容量"
        self.space.setText(f"空き容量　{_space(free)}　　　{needed}　{_space(self.probe.get('required'))}")
        ok = self.probe.get("ok") is True and bool(self.probe.get("path"))
        set_kind(self.storage_status, "success" if ok else "danger")
        ready = ("開始可能　取込中も空き容量を確認します" if self.plan()[0] is None else
                 "保存可能　実行ごとに別のフォルダーを作成します")
        self.storage_status.setText(ready if ok else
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
        self.start_snapshot = (path, match, *self.plan()) if ok and match else None
        self._enable_start()
        quick_path, self._quick_path = self._quick_path, None
        if (self.mode == "demo" and self.isVisible() and quick_path and quick_path == path
                and not uncertain and self.start.isEnabled()):
            self._start()

    def _enable_start(self):
        self.start.setEnabled(self.count_valid() and self.start_snapshot is not None and not self.debounce.isActive()
                              and (self.acknowledge.isHidden() or self.acknowledge.isChecked()))

    def _start(self):
        if self.start.isEnabled() and self.count_valid() and (self.fields(), *self.plan()) == self._snapshot:
            self.startRequested.emit(self.fields(), self.scenario.currentData())

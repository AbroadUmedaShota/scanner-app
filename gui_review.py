"""Offline review of one recorded run. No acquisition or image editing."""
from datetime import datetime
from functools import partial
from html import escape

from PySide6.QtCore import Qt, QSize, QSignalBlocker, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QShortcut
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLineEdit, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from gui_canvas import Canvas
from gui_records import (REASONS, STATES, read_image, record_decision, remember_face,
                         review_status, run_folder)
from gui_review_rail import Rail, configure_jump
from gui_theme import ComboBox, button, icon, label, set_kind
from scan_plan import MAX_FACES, plan_from, target_faces


def _row(layout, *widgets, padding=0, spacing=6):
    row = QHBoxLayout()
    row.setContentsMargins(padding, 0, padding, 0)
    row.setSpacing(spacing)
    for item in widgets:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    layout.addLayout(row)
    return row


def _text(kind="muted"):
    result = label("", kind)
    result.setWordWrap(True)
    result.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    result.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return result


def _tool(name, hint):
    item = button("")
    item.setIcon(icon(name, "#152234", 20))
    item.setIconSize(QSize(20, 20))
    item.setFixedSize(32, 32)
    item.setToolTip(hint)
    item.setAccessibleName(hint)
    return item


def _thumbnail(read):
    return read().scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def _next(numbers, n):
    return next((i for i in numbers if i > n), numbers[0] if numbers else n)


class _SingleClick(QPushButton):
    """A double click must not act on the face selected after the first click."""
    def mouseDoubleClickEvent(self, event):
        event.accept()


class ReviewPage(QWidget):
    backRequested = Signal()
    replayRequested = Signal(str)
    navChanged = Signal()
    _ready = Signal(int, int, str, int, object)
    _verified = Signal(int, int)
    _total = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("reviewPage")
        self.setStyleSheet("""
            #reviewPage, #reviewBar, #reviewFooter { background: white; }
            #reviewBar, #reviewFooter { border-top: 1px solid #cfd7e0; }
            #reviewFooter { background: #fcfdff; }
            #reviewBar QPushButton, #reviewFooter QPushButton {
                background:transparent; color:#152234; border:1px solid transparent;
                border-radius:6px; font-size:14px; padding:0 6px; font-weight:500; }
            #reviewBar QPushButton:hover, #reviewFooter QPushButton:hover { background:#edf1f7; }
            #reviewBar QPushButton:focus, #reviewFooter QPushButton:focus { border-color:#1559cc; }
            #reviewBar QPushButton:disabled, #reviewFooter QPushButton:disabled { color:#8291a4; }
            #reviewBar QPushButton#verdict { font-size:15px; font-weight:600; padding:0 2px; }
            #reviewBar QPushButton#inspect { color:#154fdd; }
            #reviewBar QPushButton#approve {
                color:#0b4bce; border:1px solid #3064da; font-weight:600; padding:0 9px; }
            #reviewBar QPushButton#approve:disabled { color:#697a8f; border-color:#cdd6e2; }
            #reviewFooter QComboBox, QSpinBox#faceJump {
                padding:0 3px; border:1px solid transparent; background:transparent; font-weight:600; }
            #reviewFooter QComboBox:focus, QSpinBox#faceJump:focus { border-color:#1559cc; }
            QSpinBox#faceJump { font-size:15px; color:#152234; }
            #reviewFooter QComboBox:hover, QSpinBox#faceJump:hover { background:#edf1f7; }
            #reviewFooter QPushButton#held { color:#86530c; }
            QDialog#reviewDetails, #reviewDetails QScrollArea, #reviewInfo,
            QDialog#decisionDetails, #decisionDetails QScrollArea {
                background:white; }
        """)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._ready.connect(self._completed)
        self._generation = self._selection = self._writing = self._pending = 0
        self._saving = False
        self._n, self.run_id = 1, ""
        self.status, self.fields = {}, {}
        self.matches, self._undo = [], []
        self._loaded, self._partners, self._thumbs_requested = set(), set(), set()
        self._fault = ""
        self._refresh = QTimer(self, interval=0, singleShot=True)
        self._refresh.timeout.connect(self._load_visible)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.message = _text("warning")
        self.message.hide()
        self._success_timer = QTimer(self, singleShot=True, interval=2300)
        self._success_timer.timeout.connect(self.message.hide)
        layout.addWidget(self.message)
        self.verification = QProgressBar()
        self.verification.setAccessibleName("画像と記録の照合")
        self.verification.setTextVisible(False)
        self.verification.setFixedHeight(4)
        self.verification.setRange(0, 0)
        self.verification.hide()
        self._total.connect(self._verification_total)
        self._verified.connect(self._verification_progress)
        layout.addWidget(self.verification)
        self.body = QWidget()
        self.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        columns = QHBoxLayout(self.body)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(0)
        self.left = self.rail = Rail()
        for name in ("only", "category", "thumbs", "sheets", "empty", "count", "scroll"):
            setattr(self, name, getattr(self.rail, name))
        self.rail.filterChanged.connect(self._filter)
        self.rail.faceRequested.connect(self.select_face)
        self.scroll.verticalScrollBar().valueChanged.connect(self._queue_refresh)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._queue_refresh)
        columns.addWidget(self.rail)
        self.center = QWidget()
        self.center.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        editor = QVBoxLayout(self.center)
        editor.setContentsMargins(0, 0, 0, 0)
        editor.setSpacing(0)
        self.canvas = Canvas()
        editor.addWidget(self.canvas, 1)
        self._navigation()
        self._actions(editor)
        columns.addWidget(self.center, 1)
        layout.addWidget(self.body, 1)
        self._footer(layout)
        self._dialogs()
        self._enable(False)
        for key, action in (("F8", self.next_flagged), ("Alt+Left", lambda: self._move(-1)),
                            ("Alt+Right", lambda: self._move(1)), ("Ctrl+Z", self._undo_last),
                            ("Alt+1", lambda: self._set_mode("raw")),
                            ("Alt+2", lambda: self._set_mode("png")),
                            ("Alt+3", lambda: self._set_mode("both"))):
            shortcut = QShortcut(key, self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(action)

    def _navigation(self):
        self.list_switch = _tool("panel", "原稿一覧を開閉")
        self.list_switch.setCheckable(True)
        self.list_switch.setChecked(True)
        self.list_switch.toggled.connect(self._sidebar)
        self.canvas.focusRequested.connect(self._sidebar)
        self.canvas.faceRequested.connect(self.select_face)
        self.prev, self.next = _tool("left", "前の面  Alt+←"), _tool("right", "次の面  Alt+→")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.next.clicked.connect(lambda: self._move(1))
        self.jump = QSpinBox()
        self.jump.setObjectName("faceJump")
        self.jump.setButtonSymbols(QSpinBox.NoButtons)
        self.jump.setAlignment(Qt.AlignCenter)
        self.jump.setAccessibleName("面番号")
        self.jump.setToolTip("面番号を指定（転送順）")
        self.jump.setRange(0, 0)
        self.jump.setKeyboardTracking(False)
        self.jump.setFixedSize(66, 32)
        self.jump.valueChanged.connect(self.select_face)
        self.position = label("", "muted")
        self.position.setToolTip("表・裏は転送順による仮表示です。")
        for item in (self.list_switch, self.prev, self.jump, self.next, self.position):
            item.setProperty("preview", True)
            self.canvas.nav.addWidget(item)
        self.canvas.viewChanged.connect(self._queue_refresh)

    def _actions(self, layout):
        self.actions = QFrame()
        self.actions.setObjectName("reviewBar")
        self.verdict = button("")
        self.verdict.setObjectName("verdict")
        self.verdict.setIconSize(QSize(23, 23))
        self.verdict.clicked.connect(self._details)
        self.detail = label("", "muted")
        self.detail.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.inspect = button("原画と比較")
        self.inspect.setObjectName("inspect")
        self.inspect.clicked.connect(lambda: self._set_mode("both"))
        self.next_issue = _tool("warn", "次の指摘へ  F8")
        self.next_issue.clicked.connect(self.next_flagged)
        self.undo = _SingleClick()
        self.undo.setIcon(icon("undo", "#152234", 20))
        self.undo.setIconSize(QSize(20, 20))
        self.undo.setFixedSize(32, 32)
        self.undo.setAccessibleName("直前の判定を取り消す  Ctrl+Z")
        self.undo.setCursor(Qt.PointingHandCursor)
        self.undo.clicked.connect(self._undo_last)
        self.undo.hide()
        self.form_switch = button("判定詳細")
        self.form_switch.clicked.connect(self._details)
        self.hold = button("保留")
        self.hold.clicked.connect(lambda: self._details("hold"))
        self.approve = _SingleClick("確認して次へ")
        self.approve.setCursor(Qt.PointingHandCursor)
        self.approve.setObjectName("approve")
        self.approve.setIcon(icon("arrow", "#154fdd", 20))
        self.approve.setLayoutDirection(Qt.RightToLeft)
        self.approve.clicked.connect(self._approve)
        bar = QVBoxLayout(self.actions)
        bar.setContentsMargins(0, 0, 0, 0)
        self.action_row = _row(bar, self.verdict, self.inspect, self.detail, self.next_issue,
                               self.undo, self.form_switch, self.hold, self.approve)
        self.action_row.setStretch(2, 1)
        for item in (self.verdict, self.inspect, self.form_switch, self.hold):
            item.setFixedHeight(34)
        layout.addWidget(self.actions)

    def _footer(self, layout):
        self.footer = QFrame()
        self.footer.setObjectName("reviewFooter")
        self.back = _tool("history", "履歴へ戻る")
        self.back.clicked.connect(self.backRequested)
        self.stats = button("保存記録")
        self.stats.setToolTip("取込状況と確認記録を表示")
        self.stats.clicked.connect(lambda: self.info.open())
        self.meter = label("", "muted")
        self.handoff = label("受渡し不可", "field")
        self.handoff.setContentsMargins(8, 0, 0, 0)
        self.folder = _tool("folder", "保存先を開く")
        self.folder.clicked.connect(self._open_folder)
        self.replay = button("別に再補正")
        self.replay.setIcon(icon("refresh", "#152234"))
        self.replay.setToolTip("別のフォルダーに再補正結果を保存します。")
        self.replay.clicked.connect(lambda: self.replayRequested.emit(self.run_id))
        self.mode = ComboBox()
        self.mode.setAccessibleName("確認方式")
        self.mode.addItem("例外確認", "exceptions")
        self.mode.addItem("全件確認", "all")
        self.mode.setToolTip("例外確認は警告面だけを巡回します。受渡しには全件の確認が必要です。")
        self.mode.currentIndexChanged.connect(self._update_actions)
        self.remaining = button("残り 0 面")
        self.remaining.clicked.connect(lambda: self._cycle(self._queue()))
        self.held = button("")
        self.held.setObjectName("held")
        self.held.setToolTip("保留・要再取込の面を表示")
        self.held.clicked.connect(lambda: self._cycle(self._held()))
        self.held.hide()
        bar = QVBoxLayout(self.footer)
        bar.setContentsMargins(0, 0, 0, 0)
        self.footer_row = _row(bar, self.back, self.stats, self.meter, self.handoff, None, self.folder,
                               self.replay, self.mode, self.remaining, self.held, padding=8, spacing=5)
        for item in (self.stats, self.replay, self.mode, self.remaining, self.held):
            item.setFixedHeight(30)
        layout.addWidget(self.footer)

    def _dialogs(self):
        self.info = QDialog(self)
        self.info.setObjectName("reviewDetails")
        self.info.setWindowTitle("取込状況と確認記録")
        self.info.resize(470, 310)
        info = QVBoxLayout(self.info)
        info.setContentsMargins(20, 16, 20, 16)
        info.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body.setObjectName("reviewInfo")
        lines = QVBoxLayout(body)
        lines.setContentsMargins(0, 0, 5, 0)
        lines.setSpacing(12)
        self.bundle, self.run_label = _text("heading"), _text()
        self.summary, self.totals, self.blockers = _text("field"), _text(), _text()
        for item in (self.bundle, self.run_label, self.summary, self.totals, self.blockers):
            lines.addWidget(item)
        lines.addStretch()
        scroll.setWidget(body)
        info.addWidget(scroll, 1)
        close = button("閉じる")
        close.clicked.connect(self.info.reject)
        _row(info, None, close)
        self.dialog = QDialog(self)
        self.dialog.setObjectName("decisionDetails")
        self.dialog.setWindowTitle("判定詳細")
        self.dialog.resize(480, 325)
        form = QVBoxLayout(self.dialog)
        form.setContentsMargins(20, 14, 20, 14)
        form.setSpacing(9)
        self.face_title = label("", "heading")
        self.state = label("", "badge")
        _row(form, self.face_title, None, self.state)
        details = QScrollArea()
        details.setWidgetResizable(True)
        panel = QWidget()
        panel.setStyleSheet("QWidget { background:white; }")
        lines = QVBoxLayout(panel)
        lines.setContentsMargins(0, 0, 5, 0)
        self.flags, self.guidance, self.previous = _text("field"), _text(), _text()
        for item in (self.flags, self.guidance, self.previous):
            lines.addWidget(item)
        lines.addStretch()
        details.setWidget(panel)
        form.addWidget(details, 1)
        self.operator, self.reason = QLineEdit(), QLineEdit()
        self.operator.setPlaceholderText("この判定を行う担当者の ID")
        self.operator.setMaxLength(64)
        self.reason.setMaxLength(240)
        self.reason.setPlaceholderText("保留・要再取込は必須")
        self.decision = ComboBox()
        self.decision.setAccessibleName("判定")
        for key in ("confirmed", "hold", "rescan", "pending"):
            self.decision.addItem(STATES[key], key)
        for title, widget in (("担当 ID", self.operator), ("理由", self.reason)):
            caption = label(title, "field")
            caption.setFixedWidth(54)
            widget.setAccessibleName(title)
            _row(form, caption, widget)
            widget.textChanged.connect(self._can_save)
        self.save = button("判定を記録", "primary")
        self.save.setObjectName("recordDecision")
        self.save.clicked.connect(self._save)
        self.decision.currentIndexChanged.connect(self._can_save)
        cancel = button("キャンセル")
        cancel.clicked.connect(self.dialog.reject)
        cancel.setDefault(True)
        _row(form, self.decision, None, cancel, self.save)
        self.dialog.rejected.connect(self._cancel_details)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 1120
        self.rail.set_compact(compact)
        self.meter.setVisible(self.width() >= 970)
        self.position.setVisible(not compact)
        self.actions.setFixedHeight(49 if self.height() < 630 else 57)
        self.footer.setFixedHeight(34 if self.height() < 630 else 38)
        self.action_row.setContentsMargins(*((7, 0, 7, 0) if compact else (16, 0, 18, 0)))
        self.action_row.setSpacing(3 if compact else 8)
        self.footer_row.setSpacing(2 if compact else 5)
        self.replay.setText("再補正" if compact else "別に再補正")
        self.form_switch.setText("判定" if compact else "判定詳細")
        self.approve.setFixedSize(137 if compact else 151, 34 if compact else 37)
        self._queue_refresh()

    def _sidebar(self):
        focus = self.canvas.focus_button.isChecked()
        self.list_switch.setVisible(not focus)
        self.rail.setVisible(not focus and self.list_switch.isChecked())
        self._queue_refresh()

    def _set_mode(self, key):
        if self.canvas.isEnabled():
            self.canvas.set_mode(key)
            self.canvas.surface.setFocus()
            self._queue_refresh()

    def is_busy(self):
        return self._writing > 0

    def has_pending_work(self):
        return self._pending > 0 or self._pool.activeThreadCount() > 0 or self._refresh.isActive()

    def release_images(self):
        """Leave an idle review page without keeping full scanner frames alive."""
        if self.is_busy():
            return
        self._generation += 1
        self._selection += 1
        self._pool.clear()
        self._pending = 0
        self._refresh.stop()
        self.verification.hide()
        self._enable(False)
        self._loaded.clear()
        self._partners.clear()
        self._thumbs_requested.clear()
        self.canvas.begin_face(1)
        self.rail.reset()

    def _submit(self, key, n, action, priority=0):
        generation, selection = self._generation, self._selection
        self._pending += 1
        if key in ("cursor", "save"):
            self._writing += 1
            if self._writing == 1 or key == "save":
                self.navChanged.emit()

        def work():
            result = None
            try:
                # A rapid sequence of jumps can supersede several expensive decodes.
                if generation == self._generation and (key in ("cursor", "save", "open", "thumb")
                                                        or selection == self._selection):
                    result = action()
            except Exception:
                # Keep paths, operator details and device records out of logs.
                pass
            self._ready.emit(generation, selection, key, n, result)

        self._pool.start(work, priority)

    def _enable(self, enabled):
        self.body.setEnabled(enabled)
        for item in (self.folder, self.stats, self.mode, self.remaining, self.held):
            item.setEnabled(enabled)
        self.save.setEnabled(False)
        self.back.setEnabled(not self._saving)
        self.replay.setEnabled(enabled and self.status.get("replay_allowed", False))

    def _notice(self, text, kind="warning"):
        self._success_timer.stop()
        set_kind(self.message, kind)
        self.message.setText(text)
        self.message.setVisible(bool(text))
        if kind == "success":
            self._success_timer.start()

    def open_run(self, run_id, operator="", focus_face=None):
        if self.is_busy() or self.dialog.isVisible() or self.info.isVisible():
            return
        self._generation += 1
        self._pool.clear()
        self._pending = 0
        self._enable(False)
        self.run_id, self.status, self.fields = run_id, {}, {}
        self._fault = ""
        self._focus_face = focus_face if type(focus_face) is int and 1 <= focus_face <= MAX_FACES else None
        self._n = 1
        self.matches, self._undo = [], []
        self._loaded.clear()
        self._partners.clear()
        self._thumbs_requested.clear()
        self.operator.setText(operator)
        self.reason.clear()
        self.rail.reset()
        self.canvas.focus_button.setChecked(False)
        self.list_switch.setChecked(True)
        self._sidebar()
        self.canvas.set_mode("png")
        self.canvas.set_layout_mode("auto")
        self.canvas.begin_face(1, "照合中…", "照合中…")
        configure_jump(self.jump, 0, None)
        self.handoff.setText("受渡し不可")
        self.handoff.setToolTip("")
        self.undo.hide()
        self.held.hide()
        self.inspect.hide()
        self.stats.setText("照合中")
        self.stats.setIcon(icon("eye"))
        self.remaining.setText("残り — 面")
        self.remaining.setToolTip("")
        self.approve.setText("確認して次へ")
        self.hold.setText("保留")
        self.verdict.setIcon(icon("info"))
        for item in (self.run_label, self.bundle, self.summary, self.flags, self.guidance, self.previous,
                     self.totals, self.state, self.blockers, self.position, self.detail, self.meter, self.verdict):
            item.setText("")
            item.setToolTip("")
        progress = self._start_verification("保存記録と画像を照合しています…")
        self.navChanged.emit()
        announce = partial(self._total.emit, self._generation)
        self._submit("open", 0, partial(review_status, run_id, on_verified=progress, on_total=announce), 5)

    def _start_verification(self, message, total=0):
        self.verification.setRange(0, total)
        self.verification.setValue(0)
        self.verification.show()
        self._notice(message, "badge")
        return partial(self._verified.emit, self._generation)

    def _verification_total(self, generation, total):
        if generation == self._generation and not self.verification.isHidden() and 0 < total <= MAX_FACES:
            self.verification.setRange(0, total)
            self.message.setText(f"原画を照合中　0 / {total} 面")

    def _verification_progress(self, generation, n):
        total = self.verification.maximum()
        if (generation != self._generation or self.verification.isHidden()
                or not self.verification.value() < n <= total):
            return
        self.verification.setValue(n)
        step = "記録の最終確認中" if n == total else "原画を照合中"
        self.message.setText(f"{step}　{n} / {total} 面")

    def _completed(self, generation, selection, key, n, result):
        if generation != self._generation:
            return
        self._pending -= 1
        if key in ("cursor", "save"):
            self._writing -= 1
        if key == "cursor":
            if not result:
                self._fault = "確認記録の更新または位置の保存失敗を検出しました。履歴から開き直してください。"
                self.status.update(handoff_allowed=False, records_ok=False, can_record=False)
                self._update_summary()
                self._can_save()
                self._update_actions()
            if not self._writing:
                self.navChanged.emit()
            return
        if key == "thumb":
            self._thumbs_requested.discard(n)
            self.rail.set_image(n, result)
            if result is None:
                self._load_failed(n)
            self._queue_refresh()
            return
        if key not in ("open", "save"):
            if selection != self._selection or self._n not in self.matches:
                return
            if n == self._n and key in ("png", "raw"):
                self.canvas.set_image(key, result)
                if result is not None:
                    self._loaded.add(key)
            elif n == self.canvas.partner and key.startswith("partner_"):
                self.canvas.set_partner(key[8:], result, "画像を照合できません")
            else:
                return
            if result is None:
                self._load_failed(n)
            self._can_save()
            self._update_actions()
            return
        self._saving = False
        self.verification.hide()
        if result is None or result["run"] != self.run_id:
            self.handoff.setText("受渡し不可")
            if key == "save":
                self.status.update(handoff_allowed=False, records_ok=False, can_record=False)
                self._notice("判定の保存を確認できません。再入力せず、履歴から開き直して記録を照合してください。")
            else:
                self._notice("照合できません。履歴から開き直し、保存先と確認記録をご確認ください。")
            self._enable(False)
            self.navChanged.emit()
            return
        self.status, self.fields = result, result["fields"]
        total = len(result["faces"])
        configure_jump(self.jump, total, total)
        self.count.setText(f"{total} 面" if not total or total % 2 else f"{total // 2} 枚")
        self._enable(True)
        self.rail.set_faces(result["faces"])
        self.matches = self.rail.matches
        self._update_summary()
        if not total:
            self._filter()
        elif key == "open":
            # The acquisition operator in job.json is not evidence of who
            # reopened a run. History requires a reviewer on the first decision.
            focus = result["last_face"]
            if self._focus_face in self.matches:
                focus = self._focus_face
            elif not result["revision"] and not result.get("has_cursor") and focus == 1 and result["flagged"]:
                focus = result["flagged"][0]
            self.select_face(focus if focus in self.matches else self.matches[0],
                             remember=self._focus_face in self.matches)
        else:
            previous, advance, undo = self._change
            if undo:
                self._undo.pop()
            else:
                self._undo.append(previous)
            self._after_save(n, advance, undo)
        self.navChanged.emit()

    def _load_failed(self, n):
        self._fault = f"{n} 面目の画像を照合できません。履歴から開き直し、保存先と記録を確認してください。"
        self.status["handoff_allowed"] = False
        self.handoff.setText("受渡し不可")
        self.handoff.setToolTip(self._fault)
        self.blockers.setText(self._fault)
        self._notice(self._fault)

    def _update_summary(self):
        data = self.status
        self.run_label.setText(self.run_id)
        hint = escape(self.run_id)
        if self.fields:
            project, box, book, bundle = (self.fields.get(k, "—") for k in ("project", "box", "book", "bundle"))
            self.bundle.setText(f"{project}  /  {box}・{book}・{bundle}")
            hint += "<br>" + escape(f"案件 {project}　箱 {box}　冊子 {book}　束 {bundle}")
        self.bundle.setVisible(bool(self.fields))
        for item in (self.run_label, self.bundle):
            item.setToolTip(f"<p>{hint}</p>")
        closed = "終了確認済" if data["closed"] else "終了不明"
        saved = "保存完了" if data["complete"] else "保存未確定"
        self.stats.setText(saved)
        self.stats.setIcon(icon("good", "#0c8055") if data["complete"] else icon("warn", "#b25902"))
        self.meter.setText(f"受信 {len(data['received'])}　原画 {len(data['raw'])}　補正 {len(data['png'])}")
        total = len(data["faces"])
        sheets = plan_from(data)
        plan = "すべて" if sheets is None else f"{sheets} 枚指定"
        self.summary.setText(f"{plan} ・ {closed} ・ {saved}\n{self.meter.text()} 面")
        self.summary.setToolTip(self.summary.text())
        self.meter.setToolTip(self.summary.text())
        self.totals.setText(f"確認済み {data['confirmed']}/{total}　保留 {data['hold']}　要再取込 {data['rescan']}"
                            f"\n未確認 {data['pending_count']}　判定不能 {len(data['unassessed'])}")
        message = ""
        if data["unfinished_review"]:
            message = ("未確定の判定記録があります。受渡しと更新を停止中です。ほかの画面の記録終了後に開き直し、"
                       "解消しなければ記録を削除せず管理者に照合を依頼してください。")
        elif not data["records_ok"]:
            message = "確認記録の照合に失敗しました。判定を記録できません。"
        elif not data["can_record"]:
            message = "実行結果が未確定のため閲覧のみです。機器の終了と保存状態を確認してください。"
        elif not data["complete"]:
            if data["replay_allowed"]:
                message = "原画を確保しました。保存結果を確認し、必要に応じて別の実行先に再補正できます。"
            else:
                first = data["check_sheets"]
                message = (f"{first[0]} 枚目からの排紙と保存記録を照合してください。" if first else "") + data["action"]
        if not total or total % 2 or target_faces(sheets) not in (None, total):
            message = ("受信した面がありません。" if not total else "両面の面数がそろっていません。") + "終了記録と排紙を確認してください。"
            data["handoff_allowed"] = False
        if self._fault:
            data["handoff_allowed"] = False
        reasons = [self._fault or message]
        if not data["closed"]:
            reasons.append("機器の終了が未確認です。")
        if not data["review_complete"] and total:
            reasons.append(f"受渡しには全{total}面の確認が必要です。\n例外確認では他の面の判定は変わりません。")
        if data["synthetic"]:
            reasons.append("デモのため受渡しはできません。")
        self.handoff.setText("受渡し可" if data["handoff_allowed"] else "受渡し不可")
        self.handoff.setToolTip("\n".join(filter(None, reasons)))
        self.blockers.setText(self.handoff.text() + "\n" + self.handoff.toolTip()
                              + "\n表・裏は転送順による仮表示です。")
        self._notice(self._fault or message)

    def _queue_refresh(self):
        if self.status and self.body.isEnabled():
            self._refresh.start()

    def _read(self, n, kind):
        face = self.status["faces"][n - 1]
        return partial(read_image, self.run_id, n, kind, face.get("expected"))

    def _load_visible(self):
        if not self.status or not self.body.isEnabled():
            return
        kind = self.canvas.surface.kind
        partner = self.canvas.partner
        if (self._n in self.matches and kind != "both" and kind not in self._partners
                and partner in self.canvas.surface.pages()):
            self._partners.add(kind)
            if 1 <= partner <= len(self.status["faces"]) and self.status["faces"][partner - 1][kind]:
                self._submit("partner_" + kind, partner, self._read(partner, kind), 1)
            else:
                self.canvas.set_partner(kind, None, "保存未確定")
        for n in self.rail.visible_faces():
            if self._thumbs_requested:
                break
            if self.rail.has_image(n):
                continue
            face = self.status["faces"][n - 1]
            if face["png"] or face["raw"]:
                self._thumbs_requested.add(n)
                read = self._read(n, "png" if face["png"] else "raw")
                self._submit("thumb", n, partial(_thumbnail, read))
                break
        self._update_actions()

    def _filter(self):
        if not self.status or not self.body.isEnabled():
            return
        self.matches = self.rail.matches
        if not self.matches:
            self._selection += 1
            self._loaded.clear()
            self.rail.select(None)
            self.canvas.focus_button.setChecked(False)
            self.list_switch.setChecked(True)
            self._sidebar()
            message = "該当なし・絞り込みを解除" if self.status["faces"] else "受信した面がありません"
            self.canvas.begin_face(self._n, message, message)
            for item in (self.flags, self.previous, self.guidance, self.state, self.reason, self.position):
                item.clear()
            self._update_actions()
            self._can_save()
            return
        if self._n not in self.matches:
            self.select_face(self.matches[0])
        elif not self.position.text():
            self.select_face(self._n, remember=False)
        else:
            self.rail.select(self._n)
            self._update_actions()
            self._queue_refresh()

    def _move(self, delta):
        if self._n in self.matches:
            index = self.matches.index(self._n) + delta
            if 0 <= index < len(self.matches):
                self.select_face(self.matches[index])

    def _cycle(self, numbers):
        if numbers:
            target = _next(numbers, self._n)
            if target != self._n:
                self.select_face(target)

    def _issues(self):
        return [n for n in self.matches if self.status["faces"][n - 1]["flags"]
                and self.status["faces"][n - 1]["state"] != "confirmed"]

    def next_flagged(self):
        self._cycle(self._issues())

    def _held(self):
        return [n for n in self.matches if self.status["faces"][n - 1]["state"] in ("hold", "rescan")]

    def _queue(self):
        numbers = self._issues() if self.mode.currentData() == "exceptions" else self.matches
        return [n for n in numbers if self.status["faces"][n - 1]["state"] == "pending"]

    def select_face(self, n, *, remember=True):
        if self._saving or not self.status or not self.body.isEnabled() or self.dialog.isVisible():
            return
        with QSignalBlocker(self.jump):
            self.jump.setValue(n if n in self.matches else self._n)
        if n not in self.matches:
            return
        if self._success_timer.isActive():
            self._success_timer.stop()
            self.message.hide()
        self.canvas.setEnabled(True)
        self._selection += 1
        self._n = n
        self._loaded.clear()
        self._partners.clear()
        face = self.status["faces"][n - 1]
        self.rail.select(n)
        self.position.setText(f"{(n+1)//2}枚目・{'表' if n % 2 else '裏'}")
        self.face_title.setText(f"{self.position.text()}　{n} 面（転送順）")
        self.state.setText(STATES[face["state"]])
        flags = face["flags"]
        self.flags.setVisible(bool(flags))
        self.flags.setText(" ・ ".join(flags.values()))
        self.guidance.setText("\n".join(REASONS[k][1] for k in flags)
                              or "原画と補正後の四辺、傾き、向きを確認してください。")
        self.previous.setVisible(bool(face["at"]))
        self.previous.clear()
        if face["at"]:
            date = datetime.fromisoformat(face["at"]).astimezone().strftime("%Y/%m/%d %H:%M")
            self.previous.setText(f"{date}　担当 {face['operator']}\n{face['reason']}".rstrip())
        self._reset_fields()
        self.canvas.begin_face(n, *("読込中…" if face[k] else "保存未確定" for k in ("raw", "png")))
        if not face["png"] and face["raw"]:
            self.canvas.set_mode("both")
        for kind in ("png", "raw"):
            if face[kind]:
                self._submit(kind, n, self._read(n, kind), 2)
        self._queue_refresh()
        self._update_actions()
        self._can_save()
        if remember and self.status["records_ok"]:
            self._submit("cursor", n, partial(remember_face, self.run_id, n, self.status["revision"]), 3)

    def _reset_fields(self):
        face = self.status["faces"][self._n - 1]
        available = face["raw"] and face["png"] and self.status["can_record"]
        self.decision.model().item(self.decision.findData("confirmed")).setEnabled(available)
        state = face["state"]
        if state == "pending" and not face["at"] and available:
            state = "confirmed"
        elif state == "confirmed" and not available:
            state = "pending"
        self.decision.setCurrentIndex(self.decision.findData(state))
        self.reason.setText(face["reason"])

    def _details(self, state=None):
        if not self._active():
            return
        self._detail_advance = state == "confirmed"
        self._draft_operator = self.operator.text()
        self._reset_fields()
        if state:
            self.decision.setCurrentIndex(self.decision.findData(state))
        for widget in (self.decision, self.reason, self.operator):
            widget.setEnabled(self.status["can_record"])
        self._can_save()
        self.dialog.open()
        focus = self.operator if not self.operator.text().strip() else self.reason
        focus.setFocus()
        focus.selectAll()

    def _cancel_details(self):
        self.operator.setText(self._draft_operator)
        self._reset_fields()

    def _active(self):
        return (not self._saving and self.body.isEnabled() and self._n in self.matches
                and not self.dialog.isVisible() and not self.info.isVisible())

    def _update_actions(self):
        if not self.status or not self.body.isEnabled():
            return
        self.jump.setEnabled(bool(self.matches))
        self.prev.setEnabled(self._n in self.matches and self._n != self.matches[0])
        self.next.setEnabled(self._n in self.matches and self._n != self.matches[-1])
        queue, held = self._queue(), self._held()
        scoped = self.only.isChecked() or self.category.currentData()
        self.remaining.setText(("絞込内 " if scoped else "残り ") + f"{len(queue)} 面")
        self.remaining.setEnabled(bool(queue))
        self.remaining.setToolTip(f"{self.mode.currentText()}の次の未確認面へ　全体の未確認 {self.status['pending_count']} 面")
        self.held.setVisible(bool(held))
        self.held.setText(f"保留等 {len(held)} 面")
        self.next_issue.setEnabled(bool(self._issues()))
        self.undo.setVisible(bool(self._undo))
        self.undo.setEnabled(bool(self._undo) and self.status["can_record"])
        for control in (self.verdict, self.form_switch):
            control.setEnabled(self._n in self.matches)
        if self._undo:
            self.undo.setToolTip(f"{self._undo[-1]['n']} 面の判定を取り消す  Ctrl+Z")
        if self._n not in self.matches:
            self.canvas.setEnabled(False)
            self.approve.setEnabled(False)
            self.hold.setEnabled(False)
            self.verdict.setText("該当なし")
            self.verdict.setToolTip("")
            self.detail.clear()
            self.inspect.hide()
            return
        face = self.status["faces"][self._n - 1]
        state, flags = face["state"], face["flags"]
        text, tone, color, detail = STATES[state], "info", "#667b97", ""
        if state != "pending":
            tone, color = ("good", "#0c8055") if state == "confirmed" else ("pause", "#b25902")
            detail = face["reason"] or self.flags.text()
        elif flags:
            text, tone, color = next(iter(flags.values())), "warn", "#d47300"
            if len(flags) > 1:
                text += f" ほか{len(flags)-1}件"
        elif self.mode.currentData() == "exceptions":
            text, tone, color, detail = "警告なし", "check", "#0c8055", "例外確認の対象外"
        else:
            detail = "全件確認"
        compare = self.canvas.surface.kind == "both"
        if compare and len(self._loaded) == 2:
            detail = "左が原画、右が補正後"
        self.verdict.setIcon(icon(tone, color, 23))
        self.verdict.setText(self.verdict.fontMetrics().elidedText(
            text, Qt.ElideRight, 165 if self.width() < 1050 else 310))
        hints = (self.face_title.text(), self.flags.text(), self.guidance.text(), self.previous.text())
        self.verdict.setToolTip("<p>" + "<br>".join(escape(t) for t in hints if t) + "</p>")
        self.detail.setText(detail)
        self.detail.setToolTip("<p>" + escape(detail) + "</p>" if detail else "")
        self.inspect.setVisible(bool(flags) and not compare and face["raw"] and face["png"])
        self.hold.setText("理由を変更" if state == "hold" else "保留")
        self.hold.setEnabled(self.status["can_record"])
        if self._skip():
            self.approve.setText("次の未確認へ" if queue else "対象の残りなし")
            self.approve.setEnabled(bool(queue))
        else:
            self.approve.setText("確認して次へ" if any(n != self._n for n in queue) else "確認済みにする")
            self.approve.setEnabled(self.status["can_record"] and len(self._loaded) == 2)

    def _skip(self):
        face = self.status["faces"][self._n - 1]
        return face["state"] == "confirmed" or self.mode.currentData() == "exceptions" and not face["flags"]

    def _can_save(self):
        state = self.decision.currentData()
        allowed = (not self._saving and self.body.isEnabled() and self._n in self.matches
                   and self.status.get("can_record", False) and bool(self.operator.text().strip())
                   and (state != "confirmed" or len(self._loaded) == 2)
                   and (state not in ("hold", "rescan") or bool(self.reason.text().strip())))
        if allowed:
            face = self.status["faces"][self._n - 1]
            allowed = not face["at"] or (state, self.reason.text().strip()) != (face["state"], face["reason"])
        self.save.setEnabled(allowed)

    def _approve(self):
        if not self._active() or not self.approve.isEnabled():
            return
        if self._skip():
            self._cycle(self._queue())
        elif not self.operator.text().strip():
            self._details("confirmed")
        else:
            self._record(self._n, "confirmed", "", advance=True)

    def _save(self):
        if not self.dialog.isVisible() or not self.save.isEnabled():
            return
        self.dialog.accept()
        state = self.decision.currentData()
        self._record(self._n, state, self.reason.text(), advance=self._detail_advance and state == "confirmed")

    def _undo_last(self):
        if not self._undo:
            return
        previous = self._undo[-1]
        self._record(previous["n"], previous["state"], previous["reason"], undo=True)

    def _record(self, n, state, reason, *, advance=False, undo=False):
        if (self._saving or not self.body.isEnabled() or self.dialog.isVisible() or self.info.isVisible()
                or not self.status.get("can_record") or not self.operator.text().strip()):
            return
        if not undo and (n != self._n or n not in self.matches or state == "confirmed" and len(self._loaded) != 2):
            return
        previous = self.status["faces"][n - 1]
        self._change = previous, advance, undo
        self._saving = True
        self._enable(False)
        self.handoff.setText("受渡し不可")
        self.handoff.setToolTip("判定の保存を確認しています。")
        progress = None
        total = len(self.status["faces"])
        if state == "confirmed" and self.status["confirmed"] >= total - 1:
            progress = self._start_verification(f"最後の判定を保存する前に全{total}面を再照合しています…", total)
        else:
            self._notice("確認記録を保存しています…", "badge")
        action = partial(record_decision, self.run_id, n, state, self.operator.text(), reason,
                         self.status["revision"], snapshot=self.status, on_verified=progress)
        self._submit("save", n, action, 3)

    def _after_save(self, n, advance, undo):
        focus = _next(self._queue(), n) if advance else n
        if not advance and focus not in self.matches:
            # Reverting a decision can remove the very flag used by the filter.
            with QSignalBlocker(self.rail):
                self.rail.all_button.click()
            self.matches = self.rail.matches
        if not self.matches:
            self._filter()
        else:
            if focus not in self.matches:
                focus = _next(self.matches, n)
            self.select_face(focus, remember=focus != n)
        if not self.message.text():
            note = "判定を取り消しました" if undo else "判定を記録しました"
            self._notice(f"{n} 面目の{note}。", "success")

    def _open_folder(self):
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(run_folder(self.run_id)))):
                return
        except (ValueError, OSError):
            pass
        self._notice("保存先を開けません。")

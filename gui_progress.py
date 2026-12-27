"""Read-only views of committed faces during acquisition. No review verdicts here."""
from time import monotonic

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QShortcut
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QProgressBar, QSizePolicy,
                               QSpinBox, QVBoxLayout, QWidget)

from gui_canvas import Canvas
from gui_records import read_image
from gui_review_rail import Rail, configure_jump
from gui_tasks import Task
from gui_theme import button, icon, label, set_kind
from scan_plan import DEFAULT_SHEETS, MAX_FACES, target_faces

_PHASES = {"preparing": "準備中", "receiving": "受信中", "saving": "保存処理中",
           "verifying": "保存記録を照合中", "stopping": "停止処理中"}


def _navigation_icon(name, hint):
    item = button("")
    item.setProperty("preview", True)
    item.setIcon(icon(name, "#152234", 20))
    item.setIconSize(QSize(20, 20))
    item.setFixedSize(32, 32)
    item.setToolTip(hint)
    item.setAccessibleName(hint)
    return item


def _preview(run, n, kind, full):
    image = read_image(run, n, kind)
    thumb = image.scaled(200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return image if full else None, thumb


class ProgressPage(QWidget):
    stopRequested = Signal()
    openRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("progressPage")
        self.mode = self.run_id = ""
        self._generation = 0
        self._task = self._selected = self.manual_face = None
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self._tick)
        self.rail = Rail(progress=True)
        self._refresh = QTimer(self, interval=0, singleShot=True)
        self._refresh.timeout.connect(self._pump)
        self.rail.scroll.verticalScrollBar().valueChanged.connect(lambda _: self._refresh.start())
        self.canvas = Canvas()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.rail)
        pane = QVBoxLayout()
        pane.setSpacing(0)
        row.addLayout(pane, 1)
        pane.addWidget(self.canvas, 1)
        self._navigation()
        self._actions(pane)
        self._counters(pane)
        self.arrange(704)
        self.canvas.viewChanged.connect(self._pump)
        self.canvas.interacted.connect(self._pause_follow)
        self.canvas.faceRequested.connect(self.select_face)
        self.rail.faceRequested.connect(self.select_face)
        self.rail.filterChanged.connect(self._filter)
        for key, action in (("Alt+Left", lambda: self._step(-1)), ("Alt+Right", lambda: self._step(1)),
                            ("F8", self._next_issue)):
            shortcut = QShortcut(key, self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)

    def _navigation(self):
        self.list_switch = _navigation_icon("panel", "原稿一覧を開閉")
        self.list_switch.clicked.connect(self._toggle_list)
        self.canvas.focusRequested.connect(self._focus)
        self.prev = _navigation_icon("left", "前の面  Alt+←")
        self.prev.clicked.connect(lambda: self._step(-1))
        self.next = _navigation_icon("right", "次の面  Alt+→")
        self.next.clicked.connect(lambda: self._step(1))
        self.jump = QSpinBox()
        self.jump.setRange(0, 0)
        self.jump.setButtonSymbols(QSpinBox.NoButtons)
        self.jump.setKeyboardTracking(False)
        self.jump.setAlignment(Qt.AlignCenter)
        self.jump.setAccessibleName("面番号")
        self.jump.setFixedSize(66, 32)
        self.jump.setStyleSheet("QSpinBox {padding:0; border-color:transparent; background:white;}"
                                "QSpinBox:focus {border-color:#1559cc;}")
        self.jump.valueChanged.connect(self.select_face)
        self.position = label("", "muted")
        self.position.setToolTip("表・裏は転送順による仮表示です。")
        for item in (self.list_switch, self.prev, self.jump, self.next, self.position):
            self.canvas.nav.addWidget(item)

    def _actions(self, pane):
        panel = QFrame()
        panel.setObjectName("progressActions")
        panel.setStyleSheet("#progressActions {background:white; border-top:1px solid #cfd7e1;}")
        pane.addWidget(panel)
        row = self.actions = QHBoxLayout(panel)
        self.phase = label("", "badge")
        self.phase.setObjectName("phase")
        self.hint = label("")
        self.hint.setObjectName("progressHint")
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.follow = button("最新に戻る", "ghost")
        self.follow.setObjectName("followButton")
        self.follow.setIcon(icon("refresh"))
        self.follow.clicked.connect(self._follow)
        self.stop = button("停止を要求", "danger")
        self.stop.setObjectName("stopButton")
        self.stop.setIcon(icon("stop", "#B02938"))
        self.stop.clicked.connect(self._stop)
        self.review = button("画像と記録を照合", "primary")
        self.review.setObjectName("reviewButton")
        self.review.setIcon(icon("eye", "white"))
        self.review.clicked.connect(lambda: self.openRequested.emit(self.run_id))
        row.addWidget(self.phase)
        row.addWidget(self.hint, 1)
        for item in (self.follow, self.stop, self.review):
            item.setFixedHeight(36)
            row.addWidget(item)

    def _counters(self, pane):
        footer = QFrame()
        footer.setObjectName("progressFooter")
        # Do not propagate wide progress-bar hints before the narrow layout
        # has had its first resize event.
        footer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        footer.setStyleSheet("#progressFooter {background:#fafbfd; border-top:1px solid #d5dee8;}")
        pane.addWidget(footer)
        layout = self.stats = QVBoxLayout(footer)
        row = self.count_row = QHBoxLayout()
        layout.addLayout(row)
        self.bars, self.values = {}, {}
        for key, title in (("received", "受信"), ("raw", "原画"), ("png", "補正")):
            value = self.values[key] = label("", "field")
            value.setObjectName(key + "Count")
            bar = self.bars[key] = QProgressBar()
            bar.setRange(0, 1)
            bar.setObjectName(key + "Bar")
            bar.setAccessibleName(title + "面数")
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            bar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            bar.setMaximumWidth(75)
            value.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
            row.addWidget(value)
            row.addWidget(bar, 1)
        self.warning = button("要確認 0", "ghost")
        self.warning.setObjectName("progressWarnings")
        self.warning.setFixedHeight(27)
        self.warning.setStyleSheet("QPushButton {padding:0 6px; font-size:13px;}"
                                   "QPushButton:disabled {background:transparent; border:none; color:#52647b;}")
        self.warning.clicked.connect(self._next_issue)
        row.addWidget(self.warning)
        self.elapsed = label("", "muted")
        self.elapsed.setObjectName("elapsed")
        row.addWidget(self.elapsed)
        detail = QHBoxLayout()
        layout.addLayout(detail)
        self.queue = label("", "muted")
        self.queue.setObjectName("backlog")
        self.queue.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        detail.addWidget(self.queue, 3)
        self.context = label("", "muted")
        self.context.setObjectName("progressContext")
        detail.addWidget(self.context)
        self.identity = label("", "muted")
        self.identity.setObjectName("runId")
        self.identity.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.identity.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        detail.addWidget(self.identity, 1)

    def resizeEvent(self, event):
        self.arrange(self.height())
        self._refresh.start()
        super().resizeEvent(event)

    def arrange(self, height):
        narrow = self.width() < 1150
        self.rail.set_compact(narrow or height < 520)
        self.position.setVisible(not narrow)
        self.identity.setVisible(not narrow)
        self.actions.setContentsMargins(11, 5 if height < 520 else 10, 11, 5 if height < 520 else 10)
        self.stats.setContentsMargins(12, 1 if height < 520 else 4, 12, 5)
        self.stats.setSpacing(1)
        self.count_row.setSpacing(6 if narrow else 10)
        for bar in self.bars.values():
            bar.setMaximumWidth(49 if narrow else 75)

    def _focus(self, enabled):
        if enabled:
            self._was_open = not self.rail.isHidden()
            self.rail.hide()
        else:
            self.rail.setVisible(self._was_open)
        self.list_switch.setEnabled(not enabled)
        self._refresh.start()

    def _toggle_list(self):
        self.rail.setVisible(self.rail.isHidden())
        if self._selected and self.rail.isVisible():
            self.rail.select(self._selected)
            self._refresh.start()

    def begin(self, mode, recording=None, *, sheets=DEFAULT_SHEETS, total_faces=None):
        self._generation += 1
        self.mode, self.run_id = mode, ""
        self._selected = self.manual_face = None
        self._available = {"raw": set(), "png": set()}
        self._failed = set()
        self._following = True
        self.stopping = False
        self.rail.reset()
        self.rail.show()
        self.canvas.begin_face(1, "原画の保存待ち", "補正画像の保存待ち")
        self.canvas.set_mode("png")
        self.canvas.set_layout_mode("auto")
        self.canvas.focus_button.setChecked(False)
        self.list_switch.setEnabled(True)
        set_kind(self.phase, "badge")
        self.started = self.updated = monotonic()
        self.state = dict(phase="preparing", received=0, raw=0, png=0, warnings=[], pending_bytes=0,
                          sheets=sheets, total_faces=target_faces(sheets) if total_faces is None else total_faces)
        self.identity.setText(f"元の実行　{recording}" if recording else "実行IDを発行中")
        self.identity.setToolTip(self.identity.text())
        self.phase.setToolTip("")
        self.hint.setToolTip("")
        self.follow.hide()
        self.stop.setVisible(mode != "live")
        self.stop.setEnabled(mode != "live")
        self.review.hide()
        self.timer.start()
        self.observe({})

    def observe(self, data):
        if not self.timer.isActive():
            return
        if self.run_id and data.get("run", self.run_id) != self.run_id:
            return
        self.updated = monotonic()
        self.state.update(data)
        if data.get("run"):
            self.run_id = data["run"]
            self.identity.setText(self.run_id)
            self.identity.setToolTip(self.run_id)
            self.phase.setToolTip(self.run_id)
        total = self.state["total_faces"]
        received = self.state["received"]
        size = min(MAX_FACES, max(received, total or 0))
        self.context.setText({"live": "搬送枚数不明", "replay": "再補正・機器なし", "demo": "デモ"}[self.mode]
                             + (f"　検品未確認 {total} 面" if total is not None else "　すべて・総面数未確定"))
        plan = self.state["sheets"]
        self.rail.count.setText(f"予定 {plan} 枚" if plan is not None else
                                f"{total} 面" if total is not None else "すべて")
        configure_jump(self.jump, size, total)
        for key, title in (("received", "受信"), ("raw", "原画"), ("png", "補正")):
            count = self.state[key]
            bar = self.bars[key]
            bar.setVisible(bool(total))
            bar.setRange(0, max(size, 1))
            bar.setValue(count)
            self.values[key].setText(f"{title}  {count} / {total}" if total else f"{title}  {count} 面")
        phase = self.state["phase"]
        if self.stopping:
            self.phase.setText("停止処理中" if phase == "stopping" else "停止要求済み")
        elif phase == "receiving" and total and received == total:
            self.phase.setText("保存処理中")
        else:
            self.phase.setText(_PHASES.get(phase, "状態を確認中"))
        for kind in self._available:
            self._available[kind].update(data.get(kind + "_faces", ()))
        warnings = self.state["warnings"]
        self.warning.setText(f"要確認 {len(warnings)}")
        self.warning.setEnabled(bool(self._issues()))
        first = "、".join(map(str, warnings[:12])) + ("…" if len(warnings) > 12 else "")
        self.warning.setToolTip(("次の指摘へ  F8　" + first) if warnings else "指摘なし")
        self.rail.set_progress(size, self._available["raw"], self._available["png"], set(warnings))
        self._navigate()
        self._tick()

    def _matches(self):
        saved = self._available["png"] | self._available["raw"]
        return [n for n in self.rail.matches if n in saved]

    def _issues(self):
        saved = self._available["png"] | self._available["raw"]
        return sorted(saved.intersection(self.state["warnings"]))

    def _navigate(self):
        matches = self._matches()
        n = self._selected
        if self._following:
            ready = self._available["png"]
            latest = max(ready, default=None)
            n = latest - 1 if latest and latest % 2 == 0 and latest - 1 in ready else latest
            if not n and not self.timer.isActive():
                n = next(iter(matches), None)
        elif n not in matches:
            n = next(iter(matches), None)
        if n != self._selected:
            self._selected = n
            self.rail.select(n)
            self.canvas.begin_face(n or 1, "原画の保存待ち", "補正画像の保存待ち")
        self.manual_face = None if self._following else n
        self.position.setText(f"{(n+1)//2}枚目・{'表' if n % 2 else '裏'}" if n else "")
        with QSignalBlocker(self.jump):
            self.jump.setValue(n or 1)
        self.jump.setEnabled(bool(matches))
        self.prev.setEnabled(bool(n and matches and n > matches[0]))
        self.next.setEnabled(bool(matches and (not n or n < matches[-1])))
        self.follow.setVisible(self.timer.isActive() and not self._following)
        if self.timer.isActive() and not self.stopping:
            text = "最新の用紙を表示中" if self._following else "選択した面を表示中"
            if not n:
                text = "該当する保存済みの面はありません" if self.rail.only.isChecked() else "最初の補正画像を待っています"
            if self.mode == "live":
                text += "　停止は本体で操作してください。"
            self.hint.setText(text)
        self._pump()

    def _step(self, direction):
        matches = self._matches()
        if matches:
            i = matches.index(self._selected) if self._selected in matches else -1
            if 0 <= i + direction < len(matches):
                self.select_face(matches[i + direction])

    def select_face(self, n):
        if n not in self._matches():
            with QSignalBlocker(self.jump):
                self.jump.setValue(self._selected or 1)
            return
        self._following = False
        if self._selected != n:
            self._selected = n
            self.rail.select(n)
            self.canvas.begin_face(n, "原画の保存待ち", "補正画像の保存待ち")
        self._navigate()
        self.canvas.surface.setFocus()

    def _pause_follow(self):
        if self._selected and self._following:
            self._following = False
            self._navigate()

    def _follow(self):
        if not self.timer.isActive():
            return
        if not self.rail.all_button.isChecked():
            self.rail.all_button.click()
        self._following = True
        self.canvas.set_mode("png")
        self.canvas.fit()
        self._navigate()

    def _filter(self):
        self._following = False
        self._navigate()

    def _next_issue(self):
        issues = self._issues()
        if issues:
            self.select_face(next((n for n in issues if n > (self._selected or 0)), issues[0]))

    def _wanted(self):
        if not self._selected:
            return []
        mode = self.canvas.surface.kind
        kinds = ("png", "raw") if mode == "both" else (mode,)
        return [(n, kind) for n in self.canvas.surface.pages() for kind in kinds]

    def _pump(self):
        # A single reader, no full-size queue. Obsolete preview requests are
        # dropped even if the next job opens the same face number.
        if not self.run_id or not self.isVisible() or self._task is not None:
            return
        for key in self._wanted():
            n, kind = key
            if key in self.canvas.images:
                continue
            if key in self._failed:
                message = "画像を照合できません"
            elif n not in self._available[kind]:
                name = "補正画像" if kind == "png" else "原画"
                message = name + ("の保存待ち" if self.timer.isActive() else "未確定")
            else:
                return self._request(n, kind, True)
            if self.canvas.messages.get(key) != message:
                self._display(n, kind, None, message)
        for n in self.rail.visible_faces():
            if self.rail.has_image(n):
                continue
            kind = "png" if n in self._available["png"] else "raw"
            if (kind == "raw" and self.timer.isActive()) or n not in self._available[kind]:
                continue
            if (n, kind) not in self._failed:
                return self._request(n, kind, False)

    def _request(self, n, kind, full):
        run = self.run_id
        self._requested = self._generation, run, n, kind
        self._task = Task(self, lambda _: _preview(run, n, kind, full), self._loaded)
        self._task.start()

    def _display(self, n, kind, image, message):
        setter = self.canvas.set_image if n == self._selected else self.canvas.set_partner
        setter(kind, image, message)

    def _loaded(self):
        task = self._task
        generation, run, n, kind = self._requested
        if self.isVisible() and generation == self._generation and run == self.run_id:
            key = n, kind
            image, thumb = task.result if not task.error else (None, None)
            if task.error:
                self._failed.add(key)
            if kind == "png" or n not in self._available["png"]:
                self.rail.set_image(n, thumb)
            if key in self._wanted() and (image is not None or task.error):
                self._display(n, kind, image, "画像を照合できません")
        self._task = None
        self._pump()

    def has_pending_work(self):
        return self._task is not None or self._refresh.isActive()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._refresh.stop()
        if not self.timer.isActive():
            self._generation += 1
            self._selected = None
            self.canvas.begin_face(1)

    def _tick(self):
        now = monotonic()
        elapsed = int(now - self.started)
        self.elapsed.setText(f"経過　{elapsed // 60:02}:{elapsed % 60:02}")
        state = self.state
        lag = int(now - self.updated)
        stale = f"　{lag} 秒間、更新なし" if lag >= 3 and self.timer.isActive() else ""
        self.queue.setText(f"未確定　原画 {max(0, state['received'] - state['raw'])} 面　"
                           f"補正 {max(0, state['received'] - state['png'])} 面　"
                           f"処理待ち {state['pending_bytes'] / 1048576:,.1f} MiB{stale}")
        self.queue.setToolTip(self.queue.text())

    def _stop(self):
        if self.stopping or self.mode == "live" or not self.timer.isActive():
            return
        self.stopping = True
        self.stop.setEnabled(False)
        self.phase.setText("停止要求済み")
        self.hint.setText("停止の確定を待っています。書き込み済みの画像は実行履歴から確認できます。")
        self.stopRequested.emit()

    def finish(self, run_id, error=""):
        self.timer.stop()
        self._tick()
        self.stop.hide()
        self.follow.hide()
        self.run_id = run_id or self.run_id
        if self.run_id:
            self.identity.setText(f"実行ID　{self.run_id}")
        else:
            self.identity.setText("実行ID未確認")
        self.review.setVisible(bool(self.run_id))
        self._navigate()
        received, raw, png = (self.state[k] for k in ("received", "raw", "png"))
        total = self.state["total_faces"]
        valid = (total and total <= MAX_FACES and not total % 2
                 and target_faces(self.state["sheets"]) in (None, total))
        self.queue.setText("最終通知時　" + self.queue.text())
        if not received:
            self.rail.empty.setText("受信した面がありません")
            self.canvas.begin_face(1, "原画未確定", "補正画像未確定")
        if error:
            phase, hint = "処理結果不明", error
        elif not valid:
            phase, hint = "保留・面数未確定", "受信面数と終了記録を確認してください。"
        elif received != total or raw != total:
            phase, hint = "保留・原画未確定", "原画がそろっていません。未確定面と終了記録を確認してください。"
        elif png != total:
            phase, hint = "保留・補正未確定", "原画と終了記録を照合し、再補正できるか確認してください。"
        else:
            phase, hint = "処理終了・未照合", "画像と記録を照合してから、各面を確認してください。"
        if self.stopping:
            hint = "停止要求後に処理が終了しました。" + hint
        if self.mode == "live":
            hint += " 再給紙せず、排紙と機器の終了を確認してください。"
        self.phase.setText(phase)
        complete = valid and received == raw == png == total
        set_kind(self.phase, "danger" if error else "badge" if complete else "warning")
        self.hint.setText(hint)
        self.hint.setToolTip(hint)

"""Offline review of one fixed twenty-sheet run."""
from datetime import datetime
from functools import partial
from html import escape

from PySide6.QtCore import Qt, QSize, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
                               QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from channel import BATCH
from gui_canvas import Canvas
from gui_records import (REASONS, STATES, read_image, record_decision, remember_face,
                         review_status, run_folder)
from gui_theme import button, card, icon, label


def _row(layout, *widgets):
    row = QHBoxLayout()
    row.setSpacing(6)
    for item in widgets:
        if item is None:
            row.addStretch()
        else:
            row.addWidget(item)
    layout.addLayout(row)
    return row


class _Identifier(QLabel):
    """Keep a selectable, plain-text identifier even when its display is elided."""
    def __init__(self, kind):
        super().__init__()
        self.setProperty("kind", kind)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse)

    def paintEvent(self, event):
        title = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width())
        if title == self.text():
            return super().paintEvent(event)
        painter = QPainter(self)
        painter.setPen(self.palette().windowText().color())
        painter.drawText(self.rect(), Qt.AlignLeft | Qt.AlignVCenter, title)


def _text(kind="muted"):
    result = label("", kind)
    result.setWordWrap(True)
    result.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return result


def _thumbnail(run, face):
    image = read_image(run, face, "png")
    return image.scaled(116, 148, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class ReviewPage(QWidget):
    backRequested = Signal()
    replayRequested = Signal(str)
    _ready = Signal(int, str, int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("reviewPage")
        self.setStyleSheet("""
            #reviewPage QPushButton { padding: 6px 9px; }
            #reviewPage QScrollArea, #thumbList, #reviewForm { background: white; border: none; }
            #reviewPage QToolButton { background: #F1F5FA; color: #384F69;
                border: 2px solid transparent; border-radius: 7px; font-size: 12px; }
            #reviewPage QToolButton[notice="true"] { background: #FFF2DA; color: #884800; }
            #reviewPage QToolButton:hover, #reviewPage QToolButton:focus { border-color: #92B7F2; }
            #reviewPage QToolButton:checked { background: #E6F0FF; color: #104EB9;
                border-color: #1559CC; font-weight: 700; }
            #reviewPage QToolButton:disabled { color: #798596; background: #F5F7F9; }
            #reviewPage QCheckBox { spacing: 6px; }
        """)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._ready.connect(self._completed)
        self._generation = self._writing = 0
        self._saving = False
        self._n, self.run_id = 1, ""
        self.status, self.fields = {}, {}
        self.matches = []
        self._loaded = set()
        self._narrow = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 12, 20, 14)
        layout.setSpacing(9)
        self.back = button("‹  戻る", "ghost")
        self.back.clicked.connect(self.backRequested)
        self.title = label("画像確認", "heading")
        identity = QWidget()
        names = QVBoxLayout(identity)
        names.setContentsMargins(0, 0, 0, 0)
        names.setSpacing(0)
        self.bundle, self.run_label = _Identifier("field"), _Identifier("muted")
        names.addWidget(self.bundle)
        names.addWidget(self.run_label)
        self.summary = label("", "field")
        self.summary.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Preferred)
        self.handoff = label("受渡し不可", "warning")
        self.folder = button("保存先")
        self.folder.setIcon(icon("folder"))
        self.folder.clicked.connect(self._open_folder)
        self.replay = button("別に再補正")
        self.replay.setIcon(icon("refresh"))
        self.replay.clicked.connect(lambda: self.replayRequested.emit(self.run_id))
        self.list_switch, self.form_switch = button("一覧"), button("判定")
        for switch in (self.list_switch, self.form_switch):
            switch.setCheckable(True)
            switch.setChecked(True)
        header = _row(layout, self.back, self.title, identity, self.summary,
                      self.handoff, self.folder, self.replay, self.list_switch, self.form_switch)
        header.setStretch(2, 1)
        self.message = _text("warning")
        self.message.hide()
        layout.addWidget(self.message)
        self.body = QWidget()
        # Let resizeEvent collapse the rails before their combined size hint
        # inflates a compact window.
        self.body.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        columns = QHBoxLayout(self.body)
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(10)
        self.left = self._thumbnails()
        self.center = self._viewer()
        self.right = self._inspector()
        columns.addWidget(self.left)
        columns.addWidget(self.center, 1)
        columns.addWidget(self.right)
        layout.addWidget(self.body, 1)
        self.list_switch.toggled.connect(lambda on: self._toggle(self.left, self.form_switch, on))
        self.form_switch.toggled.connect(lambda on: self._toggle(self.right, self.list_switch, on))
        for key, action in (("F8", self.next_flagged), ("Alt+Left", lambda: self._move(-1)),
                            ("Alt+Right", lambda: self._move(1)),
                            ("Alt+1", lambda: self.canvas.set_mode("raw")),
                            ("Alt+2", lambda: self.canvas.set_mode("png")),
                            ("Alt+3", lambda: self.canvas.set_mode("both"))):
            shortcut = QShortcut(key, self)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(action)
        self._enable(False)

    def _toggle(self, panel, other, on):
        if self._narrow and on:
            other.setChecked(False)
        panel.setVisible(on)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = self.width() < 1010
        if narrow != self._narrow:
            self._narrow = narrow
            self.title.setVisible(not narrow)
            self.replay.setText("再補正" if narrow else "別に再補正")
            self.list_switch.setChecked(not narrow)
            self.form_switch.setChecked(True)

    def _thumbnails(self):
        panel = card()
        panel.setFixedWidth(228)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 12, 8, 6)
        layout.setSpacing(8)
        self.count = label("", "muted")
        _row(layout, label("用紙一覧", "heading"), None, self.count)
        self.only = QCheckBox("要確認のみ")
        self.only.setObjectName("onlyFlagged")
        self.only.toggled.connect(self._filter)
        self.category = QComboBox()
        self.category.setAccessibleName("指摘の種類")
        self.category.addItem("すべての種類", "")
        for key, (title, _) in REASONS.items():
            self.category.addItem(title, key)
        self.category.currentIndexChanged.connect(self._filter)
        layout.addWidget(self.only)
        layout.addWidget(self.category)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("thumbList")
        items = QVBoxLayout(container)
        items.setContentsMargins(0, 0, 2, 0)
        items.setSpacing(5)
        self.thumbs, self.sheets = {}, []
        for sheet in range(1, BATCH // 2 + 1):
            pair = QWidget()
            self.sheets.append(pair)
            row = QHBoxLayout(pair)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            row.addWidget(label(f"{sheet:02}", "field"))
            for n in (sheet * 2 - 1, sheet * 2):
                thumb = self.thumbs[n] = QToolButton()
                thumb.setCheckable(True)
                thumb.setFixedSize(75, 103)
                thumb.setIconSize(QSize(58, 74))
                thumb.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
                thumb.setObjectName(f"face{n}")
                thumb.setCursor(Qt.PointingHandCursor)
                thumb.clicked.connect(lambda _, number=n: self.select_face(number))
                row.addWidget(thumb)
            items.addWidget(pair)
        self.empty = _text()
        self.empty.setText("該当する面はありません。")
        items.addWidget(self.empty)
        items.addStretch()
        self.scroll.setWidget(container)
        layout.addWidget(self.scroll, 1)
        return panel

    def _viewer(self):
        panel = card()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        self.canvas = Canvas()
        layout.addWidget(self.canvas, 1)
        self.prev, self.next = button("‹"), button("›")
        self.prev.setAccessibleName("前の面")
        self.next.setAccessibleName("次の面")
        self.prev.clicked.connect(lambda: self._move(-1))
        self.next.clicked.connect(lambda: self._move(1))
        self.jump = QSpinBox()
        self.jump.setButtonSymbols(QSpinBox.NoButtons)
        self.jump.setAlignment(Qt.AlignCenter)
        self.jump.setAccessibleName("面番号")
        self.jump.setRange(1, BATCH)
        self.jump.setKeyboardTracking(False)
        self.jump.setSuffix(" / 40")
        self.jump.valueChanged.connect(self.select_face)
        self.position = label("", "field")
        self.next_issue = button("次の指摘  F8")
        self.next_issue.clicked.connect(self.next_flagged)
        _row(layout, self.prev, self.jump, self.next, None, self.position, None, self.next_issue)
        return panel

    def _inspector(self):
        panel = card()
        panel.setFixedWidth(276)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(13, 12, 13, 12)
        self.state = label("", "badge")
        _row(layout, label("確認記録", "heading"), None, self.state)
        self.totals = _text()
        layout.addWidget(self.totals)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        form = QWidget()
        form.setObjectName("reviewForm")
        fields = QVBoxLayout(form)
        fields.setContentsMargins(0, 2, 6, 2)
        fields.setSpacing(7)
        self.flags, self.guidance, self.previous = _text("warning"), _text(), _text()
        fields.addWidget(self.flags)
        fields.addWidget(self.guidance)
        fields.addWidget(self.previous)
        self.operator = QLineEdit()
        self.operator.setMaxLength(64)
        self.decision = QComboBox()
        for key in ("confirmed", "hold", "rescan", "pending"):
            self.decision.addItem(STATES[key], key)
        self.reason = QLineEdit()
        self.reason.setMaxLength(240)
        self.reason.setPlaceholderText("保留・要再取込は必須")
        for title, widget in (("担当 ID", self.operator), ("理由", self.reason)):
            widget.setAccessibleName(title)
            caption = label(title, "field")
            caption.setFixedWidth(46)
            _row(fields, caption, widget)
        fields.addStretch()
        scroll.setWidget(form)
        layout.addWidget(scroll, 1)
        self.save = button("判定を記録", "primary")
        self.save.setObjectName("recordDecision")
        self.save.clicked.connect(self._save)
        self.save.setIcon(icon("check", "white"))
        self.decision.currentIndexChanged.connect(self._can_save)
        self.reason.textChanged.connect(self._can_save)
        self.operator.textChanged.connect(self._can_save)
        self.decision.setAccessibleName("判定")
        _row(layout, self.decision, self.save)
        return panel

    def is_busy(self):
        return self._writing > 0

    def has_pending_work(self):
        return self.is_busy() or self._pool.activeThreadCount() > 0

    def _submit(self, key, n, action, priority=0):
        generation = self._generation
        if key in ("cursor", "save"):
            self._writing += 1

        def work():
            try:
                result = action()
            except Exception:
                # Device records, operator text and paths must not appear in logs.
                result = None
            self._ready.emit(generation, key, n, result)

        self._pool.start(work, priority)

    def _enable(self, enabled):
        self.body.setEnabled(enabled)
        self.back.setEnabled(not self._saving)
        self.folder.setEnabled(enabled)
        self.replay.setEnabled(enabled and self.status.get("replay_allowed", False))

    def _notice(self, text, kind="warning"):
        if self.message.property("kind") != kind:
            self.message.setProperty("kind", kind)
            self.message.style().unpolish(self.message)
            self.message.style().polish(self.message)
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def open_run(self, run_id, operator=""):
        if self.is_busy():
            return
        self._generation += 1
        self._pool.clear()
        self._enable(False)
        self.run_id, self.status, self.fields = run_id, {}, {}
        self.matches = []
        self._loaded.clear()
        self.only.setChecked(False)
        self.category.setCurrentIndex(0)
        self.operator.setText(operator)
        self.reason.clear()
        self.run_label.clear()
        self.run_label.setToolTip("")
        self.bundle.clear()
        self.bundle.setToolTip("")
        self.bundle.hide()
        self.handoff.setText("受渡し不可")
        for item in (self.summary, self.flags, self.guidance, self.previous, self.totals, self.state):
            item.clear()
        for view in self.canvas.views.values():
            view.show_image()
        for thumb in self.thumbs.values():
            thumb.setIcon(QIcon())
            thumb.setText("")
            thumb.setChecked(False)
        self._notice("保存記録と画像を照合しています…")
        self._submit("open", 0, partial(review_status, run_id), 5)

    def _completed(self, generation, key, n, result):
        if key in ("cursor", "save"):
            self._writing -= 1
        if generation != self._generation:
            return
        if key == "cursor":
            if not result:
                self._notice("確認位置を保存できません。保存先をご確認ください。")
            return
        if key == "thumb":
            if result is not None:
                self.thumbs[n].setIcon(QIcon(QPixmap.fromImage(result)))
            else:
                self.thumbs[n].setText(f"{n} 未確認")
            return
        if key in ("raw", "png"):
            if n == self._n and n in self.matches:
                self.canvas.views[key].show_image(result, "画像を照合できません")
                if result is not None:
                    self._loaded.add(key)
                else:
                    self.handoff.setText("受渡し不可")
                    self._notice("画像の読込に失敗しました。保存先と記録を確認してください。")
                self._can_save()
            return
        self._saving = False
        if result is None:
            self.handoff.setText("受渡し不可")
            if key == "save":
                self.status.update(handoff_allowed=False, records_ok=False, can_record=False)
                self._notice("判定の保存を確認できません。再入力せず、履歴から開き直して記録を照合してください。")
            else:
                self._notice("照合できません。履歴から開き直し、保存先と確認記録をご確認ください。")
            self._enable(False)
            return
        self.status, self.fields = result, result["fields"]
        self.run_label.setText(self.run_id)
        hint = escape(self.run_id)
        if self.fields:
            project, box, book, bundle = (self.fields.get(k, "—") for k in ("project", "box", "book", "bundle"))
            self.bundle.setText(f"{project}  /  {box}・{book}・{bundle}")
            self.bundle.show()
            hint += "<br>" + escape(f"案件 {project}　箱 {box}　冊子 {book}　束 {bundle}")
        for item in (self.run_label, self.bundle):
            item.setToolTip(f"<p>{hint}</p>")
        if not self.operator.text():
            self.operator.setText(self.fields.get("operator", ""))
        self._enable(True)
        self._update_summary()
        self._filter(focus=result["last_face"])
        if key == "open":
            for face in result["faces"]:
                if face["png"]:
                    number = face["n"]
                    self._submit("thumb", number, partial(_thumbnail, self.run_id, number))
        elif result["complete"]:
            self._notice(f"{n} 面目の判定を記録しました。", "success")

    def _update_summary(self):
        data = self.status
        closed = "終了確認済" if data["closed"] else "終了不明"
        saved = "保存完了" if data["complete"] else "保存未確定"
        self.summary.setText(f"{closed} ・ {saved}　原画 {len(data['raw'])}　補正 {len(data['png'])}")
        self.summary.setToolTip(self.summary.text())
        self.handoff.setText("受渡し可" if data["handoff_allowed"] else "受渡し不可")
        self.totals.setText(f"確認済み {data['confirmed']}/40　保留 {data['hold']}　再取込 {data['rescan']}"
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
        self._notice(message)

    def _filter(self, *_, focus=None):
        if not self.status or not self.body.isEnabled():
            return
        faces = self.status["faces"]
        criterion = self.category.currentData()
        self.matches = [f["n"] for f in faces if (not self.only.isChecked() or f["flags"])
                        and (not criterion or criterion in f["flags"])]
        self.count.setText(f"要確認 {len(self.status['flagged'])} 面")
        self.empty.setVisible(not self.matches)
        for i, sheet in enumerate(self.sheets):
            sheet.setVisible(i * 2 + 1 in self.matches or i * 2 + 2 in self.matches)
        for face in faces:
            n = face["n"]
            thumb = self.thumbs[n]
            side = "表" if n % 2 else "裏"
            hint = "欠" if not face["png"] else "!" if face["flags"] else ""
            if face["state"] == "confirmed":
                hint = "✓" + hint
            thumb.setText(f"{side} {n:02} {hint}".strip())
            thumb.setToolTip(f"{(n+1)//2} 枚目・{side}　{STATES[face['state']]}\n" + "、".join(face["flags"].values()))
            thumb.setProperty("notice", bool(face["flags"]))
            thumb.style().unpolish(thumb)
            thumb.style().polish(thumb)
            thumb.setEnabled(n in self.matches)
        self.next_issue.setEnabled(any(n in self.matches for n in self.status["flagged"]))
        self.center.setEnabled(bool(self.matches))
        self.right.setEnabled(bool(self.matches))
        if not self.matches:
            self._loaded.clear()
            for view in self.canvas.views.values():
                view.show_image(None, "該当なし・絞り込みを解除")
            for item in (self.flags, self.previous, self.guidance, self.state, self.reason, self.position):
                item.clear()
            self.save.setEnabled(False)
            return
        requested = focus or self._n
        n = requested if requested in self.matches else self.matches[0]
        self.select_face(n, remember=n != requested)

    def _move(self, delta):
        if self._n in self.matches:
            index = self.matches.index(self._n) + delta
            if 0 <= index < len(self.matches):
                self.select_face(self.matches[index])

    def next_flagged(self):
        if not self.status or not self.body.isEnabled():
            return
        options = [n for n in self.status["flagged"] if n in self.matches]
        if options:
            self.select_face(next((n for n in options if n > self._n), options[0]))

    def select_face(self, n, *, remember=True):
        if self._saving or not self.status or not self.body.isEnabled():
            return
        if n not in self.matches:
            self.jump.blockSignals(True)
            self.jump.setValue(self._n)
            self.jump.blockSignals(False)
            return
        self._n = n
        face = self.status["faces"][n - 1]
        for number, thumb in self.thumbs.items():
            thumb.setChecked(number == n)
        self.scroll.ensureWidgetVisible(self.thumbs[n])
        self.jump.blockSignals(True)
        self.jump.setValue(n)
        self.jump.blockSignals(False)
        self.prev.setEnabled(n != self.matches[0])
        self.next.setEnabled(n != self.matches[-1])
        self.position.setText(f"{(n+1)//2} 枚目・{'表' if n % 2 else '裏'}（転送順）")
        self.state.setText(STATES[face["state"]])
        flags = face["flags"]
        self.flags.setVisible(bool(flags))
        self.flags.setText(" ・ ".join(flags.values()))
        self.guidance.setText("\n".join(REASONS[k][1] for k in flags)
                              or "原画と補正後の四辺、傾き、向きを確認してください。")
        self.previous.setVisible(bool(face["at"]))
        if face["at"]:
            date = datetime.fromisoformat(face["at"]).astimezone().strftime("%Y/%m/%d %H:%M")
            self.previous.setText(f"{date}　{face['operator']}\n{face['reason']}".rstrip())
        available = face["raw"] and face["png"] and self.status["can_record"]
        self.decision.model().item(self.decision.findData("confirmed")).setEnabled(available)
        state = face["state"]
        if state == "pending" and not face["at"] and available:
            state = "confirmed"
        elif state == "confirmed" and not available:
            state = "pending"
        self.decision.setCurrentIndex(self.decision.findData(state))
        self.reason.setText(face["reason"])
        self._loaded.clear()
        if not face["png"] and face["raw"]:
            self.canvas.set_mode("both")
        for kind, view in self.canvas.views.items():
            view.show_image(None, "読込中…" if face[kind] else "保存未確定")
            if face[kind]:
                self._submit(kind, n, partial(read_image, self.run_id, n, kind), 2)
        self._can_save()
        if remember and self.status["records_ok"]:
            self._submit("cursor", n, partial(remember_face, self.run_id, n), 3)

    def _can_save(self):
        state = self.decision.currentData()
        allowed = (not self._saving and self._n in self.matches and self.status.get("can_record", False)
                   and bool(self.operator.text().strip())
                   and (state != "confirmed" or len(self._loaded) == 2)
                   and (state not in ("hold", "rescan") or bool(self.reason.text().strip())))
        self.save.setEnabled(allowed)

    def _save(self):
        if not self.save.isEnabled() or self._saving or self._n not in self.matches:
            return
        self._saving = True
        self._enable(False)
        self._notice("確認記録を保存しています…")
        action = partial(record_decision, self.run_id, self._n, self.decision.currentData(),
                         self.operator.text(), self.reason.text(), self.status["revision"],
                         snapshot=self.status)
        self._submit("save", self._n, action, 3)

    def _open_folder(self):
        try:
            if QDesktopServices.openUrl(QUrl.fromLocalFile(str(run_folder(self.run_id)))):
                return
        except (ValueError, OSError):
            pass
        self._notice("保存先を開けません。")

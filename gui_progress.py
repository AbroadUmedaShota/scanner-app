"""Live counts are observations, not a verdict on the saved images."""
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QProgressBar, QVBoxLayout, QWidget

from channel import BATCH
from gui_theme import button, card, icon, label, set_kind

_PHASES = {"preparing": "準備中", "receiving": "受信中", "saving": "保存処理中",
           "verifying": "保存記録を照合中", "stopping": "停止処理中"}


class ProgressPage(QWidget):
    stopRequested = Signal()
    openRequested = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("progressPage")
        self.run_id = ""
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self._tick)
        layout = self.page = QVBoxLayout(self)
        top = QHBoxLayout()
        self.title = label("", "title")
        top.addWidget(self.title)
        top.addStretch()
        self.elapsed = label("", "heading")
        self.elapsed.setObjectName("elapsed")
        top.addWidget(self.elapsed)
        layout.addLayout(top)
        counters = card()
        panel = self.panel = QVBoxLayout(counters)
        heading = QHBoxLayout()
        self.phase = label("", "badge")
        self.phase.setObjectName("phase")
        self.identity = label("", "muted")
        self.identity.setObjectName("runId")
        heading.addWidget(self.phase)
        heading.addStretch()
        heading.addWidget(self.identity)
        panel.addLayout(heading)
        summary = QHBoxLayout()
        for key, text in (("planned", "予定　20 枚  /  40 面"), ("transported", "搬送枚数　不明"),
                          ("unreviewed", "検品未確認　40 面")):
            stat = label(text, "heading")
            stat.setObjectName(key)
            summary.addWidget(stat)
        panel.addLayout(summary)
        grid = self.grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        self.bars = {}
        self.values = {}
        for row, (key, name) in enumerate((("received", "受信"), ("raw", "原画保存"), ("png", "補正保存"))):
            grid.addWidget(label(name, "field"), row, 0)
            bar = self.bars[key] = QProgressBar()
            bar.setRange(0, BATCH)
            bar.setObjectName(key + "Bar")
            bar.setAccessibleName(name)
            bar.setTextVisible(False)
            bar.setFixedHeight(9)
            grid.addWidget(bar, row, 1)
            value = self.values[key] = label("", "heading")
            value.setObjectName(key + "Count")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(value, row, 2)
        grid.setColumnStretch(1, 1)
        panel.addLayout(grid)
        self.queue = label("", "muted")
        self.queue.setObjectName("backlog")
        self.queue.setWordWrap(True)
        panel.addWidget(self.queue)
        layout.addWidget(counters)
        details = card()
        status = self.status = QVBoxLayout(details)
        self.warning = label("")
        self.warning.setWordWrap(True)
        self.warning.setObjectName("progressWarnings")
        self.hint = label("", "muted")
        self.hint.setObjectName("progressHint")
        self.hint.setWordWrap(True)
        status.addWidget(self.warning)
        status.addWidget(self.hint)
        layout.addWidget(details)
        actions = QHBoxLayout()
        actions.addStretch()
        self.stop = button("停止を要求", "danger")
        self.stop.setObjectName("stopButton")
        self.stop.setIcon(icon("stop", "#B02938"))
        self.stop.clicked.connect(self._stop)
        self.review = button("画像と記録を照合", "primary")
        self.review.setObjectName("reviewButton")
        self.review.setIcon(icon("eye", "white"))
        self.review.clicked.connect(lambda: self.openRequested.emit(self.run_id))
        actions.addWidget(self.stop)
        actions.addWidget(self.review)
        layout.addLayout(actions)
        layout.addStretch()
        self.arrange(704)

    def arrange(self, height):
        compact = height < 570
        self.page.setContentsMargins(*((16, 8, 16, 8) if compact else (30, 20, 30, 22)))
        self.panel.setContentsMargins(*((15, 10, 15, 10) if compact else (24, 20, 24, 22)))
        self.status.setContentsMargins(*((15, 10, 15, 10) if compact else (24, 18, 24, 18)))
        self.page.setSpacing(8 if compact else 16)
        self.panel.setSpacing(7 if compact else 16)
        self.grid.setVerticalSpacing(5 if compact else 9)
        self.status.setSpacing(6 if compact else 10)

    def begin(self, mode, recording=None):
        self.mode = mode
        set_kind(self.phase, "badge")
        self.run_id = ""
        self.stopping = False
        self.started = self.updated = monotonic()
        self.state = dict(phase="preparing", received=0, raw=0, png=0, warnings=[], pending_bytes=0)
        self.title.setText({"live": "実機取込", "demo": "デモ取込", "replay": "別出力へ再補正"}[mode])
        self.identity.setText(f"元の実行　{recording}" if recording else "実行IDを発行中")
        self.hint.setText("画面からは停止できません。必要な場合は本体で停止し、排紙と機器の終了を確認してください。"
                          if mode == "live" else "処理中の画像は編集できません。停止を要求すると保存処理の終了を待ちます。")
        self.stop.setVisible(mode != "live")
        self.stop.setEnabled(mode != "live")
        self.review.hide()
        self.timer.start()
        self.observe({})

    def observe(self, data):
        if not self.timer.isActive():
            return
        self.updated = monotonic()
        self.state.update(data)
        if data.get("run"):
            self.run_id = data["run"]
            self.identity.setText(f"実行ID　{self.run_id}")
        for key, bar in self.bars.items():
            count = self.state[key]
            bar.setValue(count)
            self.values[key].setText(f"{count}  /  {BATCH} 面")
        phase = self.state["phase"]
        if self.stopping:
            self.phase.setText("停止処理中" if phase == "stopping" else "停止要求済み")
        elif phase == "receiving" and self.state["received"] == BATCH:
            self.phase.setText("保存処理中")
        else:
            self.phase.setText(_PHASES.get(phase, "状態を確認中"))
        warnings = self.state["warnings"]
        set_kind(self.warning, "warning" if warnings else "field")
        self.warning.setText("要確認の面　" + "、".join(map(str, warnings)) + "　　画像照合画面で理由を確認できます。"
                             if warnings else "現在の警告　なし")
        self._tick()

    def _tick(self):
        now = monotonic()
        elapsed = int(now - self.started)
        self.elapsed.setText(f"経過　{elapsed // 60:02}:{elapsed % 60:02}")
        state = self.state
        lag = int(now - self.updated)
        stale = f"　・　{lag} 秒間、更新なし" if lag >= 3 else ""
        self.queue.setText(f"受信後の未確定　原画 {max(0, state['received'] - state['raw'])} 面　"
                           f"補正 {max(0, state['received'] - state['png'])} 面　　　"
                           f"処理待ち　{state['pending_bytes'] / 1048576:,.1f} MiB{stale}")

    def _stop(self):
        if self.stopping or self.mode == "live" or not self.timer.isActive():
            return
        self.stopping = True
        self.stop.setEnabled(False)
        self.phase.setText("停止要求済み")
        self.hint.setText("停止の確定を待っています。書き込み済みの画像は実行履歴から確認できます。")
        self.stopRequested.emit()

    def finish(self, run_id, error=""):
        self._tick()
        self.timer.stop()
        self.stop.hide()
        self.run_id = run_id or self.run_id
        if self.run_id:
            self.identity.setText(f"実行ID　{self.run_id}")
        else:
            self.identity.setText("実行ID未確認")
        self.review.setVisible(bool(self.run_id))
        received, raw, png = (self.state[k] for k in ("received", "raw", "png"))
        self.queue.setText("最終通知時　" + self.queue.text())
        if error:
            phase, hint = "処理結果不明", error
        elif min(received, raw) < BATCH:
            phase, hint = "保留・原画未確定", "原画がそろっていません。未確定面と終了記録を確認してください。"
        elif png < BATCH:
            phase, hint = "保留・補正未確定", "原画と終了記録を照合し、再補正できるか確認してください。"
        else:
            phase, hint = "処理終了・未照合", "画像と記録を照合してから、各面を確認してください。"
        if self.stopping:
            hint = "停止要求後に処理が終了しました。" + hint
        if self.mode == "live":
            hint += " 再給紙せず、排紙と機器の終了を確認してください。"
        self.phase.setText(phase)
        set_kind(self.phase, "danger" if error else "warning" if min(received, raw, png) < BATCH else "badge")
        self.hint.setText(hint)

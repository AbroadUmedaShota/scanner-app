"""Scan Desk. Default startup is always offline practice, isolated from actual runs."""
import argparse
import sys
import threading
import uuid

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QMainWindow,
                               QMessageBox, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import gui_ops
from gui_history import HistoryPage
from gui_prepare import PreparePage
from gui_progress import ProgressPage
from gui_review import ReviewPage
from gui_tasks import Task
from gui_theme import apply_theme, button, icon, label
import storage

_MODES = {"demo": "デモ  ·  実機なし", "library": "保存データ  ·  実機なし", "live": "実機取込  ·  fi-6400"}


def _scroll(page):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    page.setMaximumWidth(1210)
    area.setWidget(page)
    return area


def _confirm(parent, title, summary, details, notice, action, *, live=False):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setObjectName("deviceConfirmation" if live else "replayConfirmation")
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(15)
    layout.addWidget(label(summary, "heading"))
    body = label(details)
    body.setWordWrap(True)
    body.setFixedWidth(458)
    layout.addWidget(body)
    layout.addWidget(label(notice, "warning" if live else "muted"))
    row = QHBoxLayout()
    row.addStretch()
    cancel = button("戻る")
    cancel.setDefault(True)
    cancel.clicked.connect(dialog.reject)
    row.addWidget(cancel)
    start = button(action, "primary")
    start.setObjectName("deviceConfirm" if live else "replayConfirm")
    if live:
        start.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    start.clicked.connect(dialog.accept)
    row.addWidget(start)
    layout.addLayout(row)
    cancel.setFocus()
    return dialog.exec() == QDialog.DialogCode.Accepted


class MainWindow(QMainWindow):
    def __init__(self, mode="demo"):
        super().__init__()
        if mode not in _MODES:
            raise ValueError("Unknown application mode")
        if mode == "demo":
            gui_ops.use_demo_storage()
        else:
            gui_ops.use_record_storage()
        self.mode = mode
        self.job = None
        self.cancel = threading.Event()
        self.confirming = False
        self.operator = ""
        self.setWindowTitle("Scan Desk  —  " + _MODES[mode])
        self.statusBar().hide()
        self.statusBar().messageChanged.connect(lambda text: self.statusBar().setVisible(bool(text)))
        screen = self.screen().availableGeometry()
        self.resize(min(1200, screen.width() - 20), min(704, screen.height() - 46))
        self.setMinimumSize(520, 390)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)
        self.history = HistoryPage()
        self.progress = ProgressPage()
        self.progress.arrange(self.height())
        self.review = ReviewPage()
        self.history_area = _scroll(self.history)
        self.progress_area = _scroll(self.progress)
        self.stack.addWidget(self.history_area)
        self.stack.addWidget(self.progress_area)
        self.stack.addWidget(self.review)
        self.history.openRequested.connect(self.open_run)
        self.progress.openRequested.connect(self.open_run)
        self.progress.stopRequested.connect(self._stop)
        self.review.backRequested.connect(self._back)
        self.review.replayRequested.connect(self._replay)
        self.prepare = None
        if self.mode == "library":
            self.show_history()
        else:
            self.prepare = PreparePage(mode)
            self.prepare_area = _scroll(self.prepare)
            self.stack.addWidget(self.prepare_area)
            self.prepare.openRequested.connect(self.open_run)
            self.prepare.startRequested.connect(self._start)
            self.prepare.arrange(self.width(), self.height())
            self.show_prepare()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "prepare", None):
            self.prepare.arrange(self.width(), self.height())
        if hasattr(self, "progress"):
            self.progress.arrange(self.height())

    def _header(self):
        bar = QFrame()
        bar.setObjectName("topBar")
        bar.setFixedHeight(62)
        row = QHBoxLayout(bar)
        row.setContentsMargins(28, 0, 28, 0)
        row.setSpacing(8)
        logo = label("")
        logo.setPixmap(icon("scanner", "white", 24).pixmap(24, 24))
        logo.setStyleSheet("background: #1559CC; border-radius: 8px; padding: 5px;")
        row.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)
        brand = label("Scan Desk")
        brand.setStyleSheet("font: bold 20px 'Segoe UI'; color: #10294C;")
        row.addWidget(brand)
        row.addSpacing(22)
        self.new = button("新規取込", "nav")
        self.new.setObjectName("navPrepare")
        self.new.setIcon(icon("new"))
        self.new.setVisible(self.mode != "library")
        self.new.clicked.connect(self.show_prepare)
        self.past = button("実行履歴", "nav")
        self.past.setObjectName("navHistory")
        self.past.setIcon(icon("history"))
        self.past.clicked.connect(self.show_history)
        for nav in (self.new, self.past):
            nav.setCheckable(True)
            nav.setFixedHeight(61)
            row.addWidget(nav)
        row.addStretch()
        badge = label(_MODES[self.mode], "warning" if self.mode == "live" else "success")
        badge.setObjectName("modeBadge")
        row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
        return bar

    def _busy(self):
        return self.job is not None or self.confirming or self.review.is_busy()

    def _nav(self):
        here = self.stack.currentWidget()
        self.new.setChecked(here is getattr(self, "prepare_area", None))
        self.past.setChecked(here in (self.history_area, self.review))
        for nav in (self.new, self.past):
            nav.setEnabled(self.job is None)

    def _navigate(self, page):
        if self._busy():
            self._nav()
            self.statusBar().showMessage("処理が終了するまでお待ちください。", 3500)
            return False
        self.stack.setCurrentWidget(page)
        self._nav()
        return True

    def show_prepare(self):
        if self.prepare and self._navigate(self.prepare_area):
            self.prepare.refresh()

    def show_history(self):
        if self._navigate(self.history_area):
            self.history.load(0)

    def _back(self):
        if self._navigate(self.history_area):
            self.history.load(self.return_index)

    def open_run(self, run_id):
        prior = self.stack.currentWidget()
        if run_id and self._navigate(self.review):
            self.return_index = self.history.index if prior is self.history_area else 0
            self.review.open_run(run_id, self.operator if prior is self.progress_area else "")

    def _start(self, fields, scenario):
        if (self._busy() or self.mode == "library" or self.stack.currentWidget() is not self.prepare_area
                or not self.prepare.start.isEnabled() or fields != self.prepare.fields()):
            return
        if self.mode == "live":
            self.confirming = True
            try:
                details = (f"案件　{fields['project']}　　　担当　{fields['operator']}\n"
                           f"箱　{fields['box']}　　　冊子　{fields['book']}　　　束　{fields['bundle']}")
                if self.prepare.prior:
                    details += "\n同じ束の記録があります。前回の結果を確認してください。"
                if not _confirm(self, "実機取込の確認", "fi-6400 で実際に給紙します", details,
                                "原稿を20枚だけ載せ、前の処理の終了と排紙を確認してください。\n"
                                "開始後は画面から停止できません。停止には本体の操作が必要です。",
                                "確認して給紙", live=True):
                    return
            finally:
                self.confirming = False
        if self.mode == "demo":
            self._execute("demo", fields, scenario=scenario, pace_demo=True)
        else:
            self._execute("live", fields, confirm_live=True)

    def _replay(self, run_id):
        if (self._busy() or self.stack.currentWidget() is not self.review or run_id != self.review.run_id
                or not self.review.status.get("replay_allowed")):
            return
        self.confirming = True
        try:
            if not _confirm(self, "再補正の確認", "別のフォルダーに再補正結果を保存します",
                            f"元の実行　{run_id}\n原画と終了記録をもう一度照合します。",
                            "機器は使用しません。以前の画像と記録はそのまま残ります。", "再補正する"):
                return
        finally:
            self.confirming = False
        fields = dict(self.review.fields)
        if fields and self.review.operator.text().strip():
            fields["operator"] = self.review.operator.text().strip()
        self._execute("replay", fields, recording=run_id)

    def _execute(self, mode, fields, **options):
        if self._busy():
            return
        self.operator = fields.get("operator", "")
        self.cancel = threading.Event()
        request_id = uuid.uuid4().hex
        self.job = Task(self, lambda emit: gui_ops.run_job(
            mode, fields, emit, self.cancel, request_id=request_id, **options), self._finished)
        self.job.progress.connect(self._observe)
        self.stack.setCurrentWidget(self.progress_area)
        self._nav()
        self.progress.begin(mode, options.get("recording"))
        self.job.start()

    def _observe(self, data):
        if self.sender() is self.job:
            self.progress.observe(data)

    def _stop(self):
        if self.job is not None and self.progress.mode != "live":
            self.cancel.set()

    def _finished(self):
        job, self.job = self.job, None
        self.statusBar().clearMessage()
        message = ""
        if job.error:
            if isinstance(job.error, storage.SpaceError):
                message = f"保存先を確認してください。{job.error}"
            elif self.cancel.is_set():
                message = "停止後の保存状態を確認できません。実行履歴を確認してください。"
            else:
                message = "処理結果を確認できません。再実行の前に、実行履歴と保存先を確認してください。"
        self.progress.finish(job.result, message)
        self._nav()

    def closeEvent(self, event):
        if (self._busy() or self.history.task or (self.prepare and self.prepare.task)
                or self.review.has_pending_work()):
            event.ignore()
            self.statusBar().showMessage("処理中です。終了を確認してから画面を閉じてください。", 4000)
        else:
            super().closeEvent(event)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan Desk  業務スキャナー", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--library", action="store_true", help="保存した実行の確認・再補正専用")
    modes.add_argument("--device", action="store_true", help="実機取込を有効化（確認操作が必要）")
    args = parser.parse_args(argv)
    app = QApplication([sys.argv[0]])
    apply_theme(app)
    try:
        window = MainWindow("live" if args.device else "library" if args.library else "demo")
    except (ValueError, KeyError, OSError):
        QMessageBox.critical(None, "起動できません", "通常の保存先とデモ専用の保存先を別々のローカルフォルダーに設定してください。")
        return 2
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

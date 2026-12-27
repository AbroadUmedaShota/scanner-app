"""Scan Desk. Default startup is always offline practice, isolated from actual runs."""
import argparse
import sys
import threading
import uuid

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QMainWindow,
                               QMessageBox, QPlainTextEdit, QScrollArea, QStackedWidget, QVBoxLayout, QWidget)

import gui_ops
from gui_history import HistoryPage
from gui_prepare import PreparePage
from gui_progress import ProgressPage
from gui_review import ReviewPage
from gui_tasks import Task
from gui_theme import apply_theme, button, icon, label, set_kind
from scan_plan import DEFAULT_SHEETS, MAX_SHEETS, plan_from, target_faces
import storage

_MODES = {"demo": "デモ  ·  実機なし", "library": "保存データ  ·  実機なし", "live": "実機取込  ·  fi-6400"}


def _scroll(page, maximum=1210):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    page.setMaximumWidth(maximum)
    area.setWidget(page)
    return area


def _confirm(parent, title, summary, details, notice, action, *, live=False, sheets=DEFAULT_SHEETS):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setObjectName("deviceConfirmation" if live else "replayConfirmation")
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(15)
    layout.addWidget(label(summary, "heading"))
    body = label(details)
    if body.sizeHint().width() > 500:
        # Even the longest uninterrupted project ID must be inspectable before approval.
        long_details = QPlainTextEdit()
        long_details.setReadOnly(True)
        long_details.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        long_details.setPlainText(details)
        long_details.setFixedSize(500, 120)
        layout.addWidget(long_details)
    else:
        layout.addWidget(body)
    message = label(notice, "warning" if live else "muted")
    message.setWordWrap(True)
    message.setFixedWidth(500)
    layout.addWidget(message)
    if live:
        loaded = f"{sheets} 枚だけを載せ" if sheets is not None else f"原稿が {MAX_SHEETS} 枚以内と確認し"
        present = QCheckBox(f"{loaded}、担当者が本体の前で立ち会っています")
        present.setObjectName("deviceAttendance")
        layout.addWidget(present)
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
        start.setEnabled(False)
        present.toggled.connect(start.setEnabled)
    start.clicked.connect(dialog.accept)
    row.addWidget(start)
    layout.addLayout(row)
    cancel.setFocus()
    approved = dialog.exec() == QDialog.DialogCode.Accepted and (not live or present.isChecked())
    dialog.deleteLater()
    return approved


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
        self._show_device = mode != "library"
        self.job = None
        self.cancel = threading.Event()
        self.confirming = False
        self.operator = ""
        self._acquired_run = ""
        self._acquired_fields = {}
        self._active_sheets = DEFAULT_SHEETS
        self._from_progress = False
        self.setWindowTitle("Scan Desk  —  " + _MODES[mode])
        self.statusBar().hide()
        self.statusBar().messageChanged.connect(lambda text: self.statusBar().setVisible(bool(text)))
        screen = self.screen().availableGeometry()
        self.resize(min(1366, screen.width() - 20), min(768, screen.height() - 46))
        self.setMinimumSize(800, 390)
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
        self.progress_area = self.progress
        self.stack.addWidget(self.history_area)
        self.stack.addWidget(self.progress_area)
        self.stack.addWidget(self.review)
        self.history.openRequested.connect(self.open_run)
        self.progress.openRequested.connect(self.open_run)
        self.progress.stopRequested.connect(self._stop)
        self.review.backRequested.connect(self._back)
        self.review.replayRequested.connect(self._replay)
        self.review.navChanged.connect(self._nav)
        self.prepare = None
        if self.mode == "library":
            self.show_history()
        else:
            self.prepare = PreparePage(mode)
            self.prepare_area = _scroll(self.prepare, 1080)
            self.stack.addWidget(self.prepare_area)
            self.prepare.openRequested.connect(self.open_run)
            self.prepare.startRequested.connect(self._start)
            self.prepare.planChanged.connect(self._fit_header)
            self.prepare.arrange(self.width(), self.height())
            self.show_prepare()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "prepare", None):
            self.prepare.arrange(self.width(), self.height())
        if hasattr(self, "progress"):
            self.progress.arrange(self.height())
        if hasattr(self, "device"):
            self._fit_header()

    def _header(self):
        bar = QFrame()
        bar.setObjectName("topBar")
        bar.setFixedHeight(57)
        row = self.header_row = QHBoxLayout(bar)
        logo = label("")
        logo.setPixmap(icon("scan", size=31).pixmap(31, 31))
        row.addWidget(logo)
        self.brand = label("Scan Desk")
        self.brand.setObjectName("brand")
        row.addWidget(self.brand)

        def divider():
            line = QFrame()
            line.setFixedSize(1, 23)
            line.setStyleSheet("background: #D0D8E3;")
            row.addWidget(line)
            return line

        row.addSpacing(4)
        divider()
        self.past = button("実行履歴", "ghost")
        self.past.setObjectName("navHistory")
        self.past.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.past.setIcon(icon("down", "#152234", 15))
        self.past.setFixedHeight(33)
        self.past.setAccessibleName("束を選ぶ・実行履歴")
        self.past.setToolTip("実行履歴から束を選ぶ")
        self.past.clicked.connect(self.show_history)
        row.addWidget(self.past)
        self.badge = label("", "muted")
        self.badge.setObjectName("modeBadge")
        row.addWidget(self.badge)
        row.addStretch()
        self.device_icon = label("")
        self.device_icon.setPixmap(icon("device", "#152234", 22).pixmap(22, 22))
        row.addWidget(self.device_icon)
        self.device = label("")
        self.device.setObjectName("deviceSpec")
        self.device.setToolTip("読取条件（接続状態を示すものではありません）")
        row.addWidget(self.device)
        self.new = button("", "ghost")
        self.new.setObjectName("navPrepare")
        self.new.setIcon(icon("tune", "#152234", 20))
        self.new.setIconSize(QSize(20, 20))
        self.new.setFixedSize(33, 33)
        self.new.setAccessibleName("スキャン条件・次の束の準備")
        self.new.setToolTip("スキャン条件を確認・次の束の準備")
        self.new.clicked.connect(self.show_prepare)
        row.addWidget(self.new)
        self.end_line = divider()
        self.action_note = label("", "field")
        self.action_note.setObjectName("headerStatus")
        row.addWidget(self.action_note)
        self.next_bundle = button("次の束をスキャン", "primary")
        self.next_bundle.setObjectName("nextBundle")
        self.next_bundle.setIcon(icon("scan", "white", 21))
        self.next_bundle.setIconSize(QSize(21, 21))
        self.next_bundle.setFixedSize(171, 37)
        self.next_bundle.clicked.connect(self._next_bundle)
        row.addWidget(self.next_bundle)
        self._fit_header()
        return bar

    def _fit_header(self):
        width = self.width()
        gap = 9 if width >= 970 else 5
        self.header_row.setContentsMargins(2 * gap, 0, 2 * gap, 0)
        self.header_row.setSpacing(gap)
        self.device_icon.setVisible(width >= 970 and self._show_device)
        self.device.setVisible(width >= 900 and self._show_device)
        separator = "   ·   " if width >= 970 else "  ·  "
        conditions = ["fi-6400", "カラー両面", "300 dpi"]
        if getattr(self, "prepare", None):
            page = self.stack.currentWidget()
            if page is self.prepare_area:
                sheets = self.prepare.plan()[0]
                conditions.append("枚数を確認" if not self.prepare.count_valid() else
                                  "すべて" if sheets is None else f"{sheets} 枚")
            elif page is self.progress_area:
                conditions.append("すべて" if self._active_sheets is None else f"{self._active_sheets} 枚")
            elif page is self.review and self.review.status:
                sheets = plan_from(self.review.status)
                received = len(self.review.status.get("received", ()))
                conditions.append(f"{sheets} 枚" if sheets is not None else f"すべて・{received} 面受信")
        self.device.setText(separator.join(conditions))

    def _busy(self):
        return self.job is not None or self.confirming or self.review.is_busy()

    def _nav(self):
        here = self.stack.currentWidget()
        reviewing = here is self.review
        progressing = here is self.progress_area
        replaying = progressing and self.progress.mode == "replay"
        self._show_device = self.mode != "library" and not replaying
        if replaying:
            mode = "再補正・機器なし"
        elif self.mode == "live":
            if progressing:
                mode = "実機取込" if self.job else "実機・終了確認"
            else:
                mode = "実機・閲覧中" if reviewing or here is self.history_area else "実機・準備"
        else:
            mode = "デモ" if self.mode == "demo" else "履歴専用"
        self.badge.setText(mode)
        self.badge.setToolTip(mode if mode != "デモ" else "合成原稿のみ・機器なし")
        set_kind(self.badge, "warning" if self.mode == "live" and not replaying else "muted")
        self._fit_header()
        bundle = (self.review.fields.get("bundle") if reviewing else
                  self._acquired_fields.get("bundle") if progressing else "")
        if bundle:
            title = self.past.fontMetrics().elidedText("束 " + bundle, Qt.ElideMiddle, 112)
            self.past.setText(title.replace("&", "&&"))
        else:
            self.past.setText("実行履歴")
        self.past.setEnabled(not self._busy())
        self.new.setVisible(self.mode != "library")
        # Keep the completed run on the explicit verification step.
        waiting = progressing and bool(self.progress.run_id)
        enabled = self.mode != "library" and not (self._busy() or waiting or (reviewing and not self.review.status))
        self.new.setEnabled(enabled)
        show_next = self.mode != "library" and (reviewing or here is self.history_area)
        self.next_bundle.setVisible(show_next)
        self.next_bundle.setEnabled(enabled and show_next)
        self.next_bundle.setText("次の束をスキャン" if reviewing else "スキャンの準備")
        self.next_bundle.setToolTip("準備画面で条件を確認します。ここでは給紙しません。" if self.mode == "live"
                                    else "次の束の保存先と重複を確認します。")
        note = ""
        if progressing:
            if self.job:
                note = "進行中　停止は本体で" if self.progress.mode == "live" else "進行中"
            else:
                note = "未照合" if waiting else "結果未確認"
        self.action_note.setText(note)
        self.action_note.setVisible(bool(note))
        self.end_line.setVisible(show_next or bool(note))

    def _navigate(self, page):
        if self._busy():
            self._nav()
            self.statusBar().showMessage("処理が終了するまでお待ちください。", 3500)
            return False
        if self.stack.currentWidget() is self.review and page is not self.review:
            self.review.release_images()
        self.stack.setCurrentWidget(page)
        self._nav()
        return True

    def show_prepare(self):
        self._prepare_next(quick=False)

    def _next_bundle(self):
        if self.next_bundle.isVisible() and self.next_bundle.isEnabled():
            self._prepare_next(quick=True)

    def _prepare_next(self, *, quick):
        if not self.prepare or not self.new.isEnabled():
            return
        prior = self.stack.currentWidget()
        if not self._navigate(self.prepare_area):
            return
        if prior is self.review and self.review.fields:
            status = self.review.status
            # Only a fresh, checked practice acquisition can skip the edit step.
            # An older run, interrupted job or changed identity needs a new decision.
            shortcut = (quick and self.mode == "demo" and self._from_progress
                        and self.review.run_id == self._acquired_run
                        and self.review.fields == self._acquired_fields
                        and all(status.get(k) is True for k in ("synthetic", "complete", "closed", "records_ok"))
                        and not status.get("hold") and not status.get("rescan"))
            from_live = self._from_progress and self.progress.mode == "live"
            self.prepare.suggest(self.review.fields, self.prepare.probe.get("path") if shortcut else None,
                                 require_operator=self.mode == "live" and not from_live)
        else:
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
            self._from_progress = prior is self.progress_area and run_id == self.progress.run_id
            if self._from_progress:
                self.review.open_run(run_id, self.operator, focus_face=self.progress.manual_face)
            else:
                self.review.open_run(run_id)
            self._nav()

    def _start(self, fields, scenario):
        if (self._busy() or self.mode == "library" or self.stack.currentWidget() is not self.prepare_area
                or not self.prepare.start.isEnabled() or not self.prepare.count_valid()
                or fields != self.prepare.fields()
                or scenario != self.prepare.scenario.currentData()):
            return
        expected = self.prepare.start_snapshot
        sheets, loaded = self.prepare.plan()
        if expected is None or expected[2:] != (sheets, loaded):
            return
        if self.mode == "live":
            self.confirming = True
            self._nav()
            try:
                details = (f"案件　{fields['project']}　　　担当　{fields['operator']}\n"
                           f"箱　{fields['box']}　　　冊子　{fields['book']}　　　束　{fields['bundle']}")
                if self.prepare.prior:
                    details += "\n同じ束の記録があります。前回の結果を確認してください。"
                plan = (f"枚数指定　{sheets} 枚（両面 {target_faces(sheets)} 面）" if sheets is not None else
                        f"すべて　給紙台が空になるまで（上限 {MAX_SHEETS} 枚）")
                if not _confirm(self, "実機取込の確認", f"fi-6400 で給紙します　{plan}", details,
                                "前の処理の終了と排紙を確認し、余分な用紙を取り除いてください。\n"
                                "途中で追加せず、必ず立ち会ってください。停止は本体で行ってください。",
                                "確認して給紙", live=True, sheets=sheets):
                    return
            finally:
                self.confirming = False
                self._nav()
            # Even an edit followed by an identical recheck invalidates this confirmation.
            if (expected is not self.prepare.start_snapshot or not self.prepare.start.isEnabled()
                    or not self.prepare.count_valid()
                    or fields != self.prepare.fields() or scenario != self.prepare.scenario.currentData()
                    or (sheets, loaded) != self.prepare.plan()):
                self.prepare.require_recheck()
                return
        if self.mode == "demo":
            self._execute("demo", fields, scenario=scenario, pace_demo=True, expected_bundle=expected,
                          sheets=sheets, loaded_sheets=loaded)
        else:
            self._execute("live", fields, confirm_live=True, expected_bundle=expected, sheets=sheets)

    def _replay(self, run_id):
        if (self._busy() or self.stack.currentWidget() is not self.review or run_id != self.review.run_id
                or not self.review.status.get("replay_allowed")):
            return
        self.confirming = True
        self._nav()
        try:
            if not _confirm(self, "再補正の確認", "別のフォルダーに再補正結果を保存します",
                            f"元の実行　{run_id}\n原画と終了記録をもう一度照合します。",
                            "機器は使用しません。以前の画像と記録はそのまま残ります。", "再補正する"):
                return
        finally:
            self.confirming = False
            self._nav()
        fields = dict(self.review.fields)
        if fields and self.review.operator.text().strip():
            fields["operator"] = self.review.operator.text().strip()
        self._execute("replay", fields, recording=run_id)

    def _execute(self, mode, fields, **options):
        if self._busy() or mode not in (self.mode, "replay") or mode == "library":
            return
        # Recording metadata may contain an earlier acquisition operator. It is
        # not an authorization to attribute a new review to that person.
        self.operator = self.review.operator.text().strip() if mode == "replay" else fields.get("operator", "")
        self._acquired_fields = dict(fields)
        self._acquired_run = ""
        self.cancel = threading.Event()
        request_id = uuid.uuid4().hex
        self.job = Task(self, lambda emit: gui_ops.run_job(
            mode, fields, emit, self.cancel, request_id=request_id, **options), self._finished)
        self.job.progress.connect(self._observe)
        if self.stack.currentWidget() is self.review:
            self.review.release_images()
        self.stack.setCurrentWidget(self.progress_area)
        if mode == "replay":
            self._active_sheets = plan_from(self.review.status)
            total = self.review.status.get("total_faces")
        else:
            self._active_sheets = options["sheets"]
            total = target_faces(self._active_sheets)
        self.progress.begin(mode, options.get("recording"), sheets=self._active_sheets, total_faces=total)
        self._nav()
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
            if self.prepare and isinstance(job.error, gui_ops.BundleChanged):
                self.progress.finish(None, "開始中止・給紙なし")
                self.stack.setCurrentWidget(self.prepare_area)
                self.prepare.require_recheck()
                self._nav()
                return
            if isinstance(job.error, storage.SpaceError):
                message = f"保存先を確認してください。{job.error}"
            elif self.cancel.is_set():
                message = "停止後の保存状態を確認できません。実行履歴を確認してください。"
            else:
                message = "処理結果を確認できません。再実行の前に、実行履歴と保存先を確認してください。"
        self.progress.finish(job.result, message)
        if not job.error and not self.cancel.is_set() and self.progress.mode == "demo":
            self._acquired_run = job.result or ""
        self._nav()

    def closeEvent(self, event):
        if (self._busy() or self.history.task or (self.prepare and self.prepare.task)
                or self.review.has_pending_work() or self.progress.has_pending_work()):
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

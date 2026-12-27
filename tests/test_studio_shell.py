"""Offscreen shell tests. Stub both viewers and all jobs, including practice."""
from importlib.util import find_spec
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to test Scan Desk")

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QInputMethodEvent, QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QPushButton, QWidget

import gui_history
import gui_ops
import gui_prepare
from gui_theme import apply_theme
import scanner_gui


class _Progress(QWidget):
    openRequested = Signal(str)
    stopRequested = Signal()
    pending = False
    run_id = ""

    def arrange(self, height):
        pass

    def begin(self, mode, recording, **options):
        self.mode, self.run_id, self.manual_face = mode, "", None

    def finish(self, run_id, message):
        self.run_id = run_id

    def has_pending_work(self):
        return self.pending


class _Review(QWidget):
    navChanged = Signal()
    backRequested = Signal()
    replayRequested = Signal(str)
    busy = False

    def __init__(self):
        super().__init__()
        self.fields, self.status = {}, {}
        self.operator = QLineEdit(self)

    def open_run(self, run_id, operator="", focus_face=None):
        self.run_id, self.focus_face = run_id, focus_face
        self.operator.setText(operator)
        self.fields, self.status = {}, {}
        self.navChanged.emit()

    def release_images(self):
        pass

    def is_busy(self):
        return self.busy

    def has_pending_work(self):
        return self.busy


class ShellTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(base),
                                     FI_DEMO_DIR=str(base / "practice"), FI_DATA_DIR=str(base / "normal")))
        self.enterContext(patch.object(scanner_gui, "ProgressPage", _Progress))
        self.enterContext(patch.object(scanner_gui, "ReviewPage", _Review))
        self.enterContext(patch.object(gui_ops, "use_record_storage"))
        guard = self.enterContext(patch.object(gui_ops, "_launch", side_effect=AssertionError("no device")))
        self.addCleanup(guard.assert_not_called)
        self.jobs = self.enterContext(patch.object(gui_ops, "run_job", return_value="sim_20000101_000000_000001"))
        self.probe = self.enterContext(patch.object(gui_ops, "preflight", return_value=dict(
            ok=True, path=str(base / "practice"), free=3 << 30, required=1 << 30)))
        self.app = QApplication.instance() or QApplication([])
        self.assertEqual(self.app.platformName(), "offscreen")
        apply_theme(self.app)

    def wait(self, condition):
        until = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), until, "Timed out waiting for a shell update")
            QTest.qWait(5)
        self.app.processEvents()

    def demo(self):
        window = scanner_gui.MainWindow()
        self.addCleanup(self.shutdown, window)
        window.show()
        self.wait(window.prepare.start.isEnabled)
        return window

    def device_form_stub(self):
        # Only the shell differs from the demo. Storage selection, capacity,
        # request handling, both viewers and the launcher are all replaced.
        self.probe.return_value["path"] = os.environ["FI_DATA_DIR"]
        window = scanner_gui.MainWindow("live")
        self.addCleanup(self.shutdown, window)
        window.show()
        for key, edit in window.prepare.edits.items():
            edit.setText("001" if key == "bundle" else "TEST")
        window.prepare.refresh()
        self.wait(window.prepare.start.isEnabled)
        return window

    def shutdown(self, window):
        window.review.busy = window.progress.pending = False
        window.prepare.debounce.stop()
        self.wait(lambda: not (window.job or window.prepare.task or window.history.task))
        self.assertTrue(window.close())
        window.deleteLater()

    def checked_review(self, window, **updates):
        window.prepare.start.click()
        window.prepare.start.click()
        self.wait(lambda: not window.job)
        self.jobs.assert_called_once()
        self.assertIs(window.stack.currentWidget(), window.progress)
        self.assertFalse(window.new.isEnabled())
        self.assertFalse(window.next_bundle.isVisible())
        self.assertEqual(window.action_note.text(), "未照合")
        window.progress.manual_face = 7
        window.progress.openRequested.emit(window.progress.run_id)
        self.assertEqual(window.review.focus_face, 7)
        self.assertFalse(window.next_bundle.isEnabled())
        window.review.fields = window.prepare.fields()
        window.review.status = dict(synthetic=True, complete=True, closed=True, records_ok=True)
        window.review.status.update(updates)
        window.review.navChanged.emit()

    def test_prepare_and_history_at_compact_sizes(self):
        window = self.demo()
        self.assertEqual(window.mode, "demo")
        self.assertEqual(window.prepare.scenario.currentData(), "mixed")
        for size in ((1366, 768), (1060, 600), (900, 456), (800, 390)):
            window.resize(*size)
            self.app.processEvents()
            self.assertEqual(window.prepare_area.verticalScrollBar().maximum(), 0)
            self.assertEqual(window.prepare_area.horizontalScrollBar().maximum(), 0)
            self.assertTrue(window.prepare.start.isVisible())
        window.resize(520, 300)
        self.assertGreaterEqual(window.width(), 800)
        self.assertGreaterEqual(window.height(), 390)
        window.past.click()
        self.wait(lambda: not window.history.task)
        self.assertEqual(window.history_area.verticalScrollBar().maximum(), 0)
        self.assertTrue(window.history.open.isVisible())
        window.next_bundle.click()
        self.wait(window.prepare.start.isEnabled)
        self.jobs.assert_not_called()
        window.progress.pending = True
        self.assertFalse(window.close())

    def test_verified_demo_advances_once_after_fresh_checks(self):
        window = self.demo()
        original = window.prepare.fields()
        self.checked_review(window)
        self.assertEqual(window.past.text(), "束 001")
        window.review.busy = True
        window.review.navChanged.emit()
        window.next_bundle.click()
        self.jobs.assert_called_once()
        window.review.busy = False
        window.review.navChanged.emit()
        window.next_bundle.click()
        window.next_bundle.click()
        self.wait(lambda: not window.prepare.task and not window.job)
        self.assertEqual(self.probe.call_count, 2)
        self.assertEqual(self.jobs.call_count, 2)
        self.assertEqual(self.jobs.call_args.args[:2], ("demo", dict(original, bundle="002")))
        self.assertEqual(self.jobs.call_args.kwargs["scenario"], "mixed")
        self.assertEqual(self.jobs.call_args.kwargs["expected_bundle"],
                         (self.probe.return_value["path"], ("", gui_history.NO_MATCH), 20, None))
        self.assertIs(window.stack.currentWidget(), window.progress)

    def test_duplicate_requires_manual_review_and_acknowledgment_expires_on_edit(self):
        window = self.demo()
        self.checked_review(window)
        prepare = window.prepare
        with patch.object(gui_prepare, "duplicate", return_value=("sim_20000101_000000_000002", "同じ束")):
            window.next_bundle.click()
            self.wait(lambda: not prepare.task)
        self.assertIs(window.stack.currentWidget(), window.prepare_area)
        self.assertTrue(prepare.previous.isVisible())
        self.assertFalse(prepare.start.isEnabled())
        self.assertFalse(prepare.acknowledge.isChecked())
        prepare.acknowledge.click()
        self.assertTrue(prepare.start.isEnabled())
        prepare.edits["bundle"].setText("")
        self.assertIsNone(prepare.start_snapshot)
        self.assertFalse(prepare.acknowledge.isChecked())
        self.assertFalse(prepare.start.isEnabled())
        self.jobs.assert_called_once()

    def test_insufficient_capacity_or_unconfirmed_end_does_not_start(self):
        window = self.demo()
        self.checked_review(window, closed=False)
        window.next_bundle.click()
        self.wait(lambda: not window.prepare.task)
        self.assertTrue(window.prepare.start.isEnabled())
        self.jobs.assert_called_once()
        self.probe.return_value = dict(ok=False, reason="容量不足")
        window.prepare.suggest(window.review.fields, window.prepare.probe["path"])
        self.wait(lambda: not window.prepare.task)
        self.assertFalse(window.prepare.start.isEnabled())
        self.jobs.assert_called_once()

    def test_settings_suggest_without_start_and_never_guess_ambiguous_ids(self):
        window = self.demo()
        self.checked_review(window)
        window.new.click()
        self.wait(window.prepare.start.isEnabled)
        self.assertEqual(window.prepare.fields()["bundle"], "002")
        self.jobs.assert_called_once()
        for value in ("", "９９", "A-009", "9" * 64):
            self.assertEqual(gui_prepare.next_bundle(value), "")
        self.assertEqual(gui_prepare.next_bundle("099"), "100")

    def test_history_and_unknown_records_never_inherit_quick_start(self):
        window = self.demo()
        self.checked_review(window)
        window.past.click()
        self.wait(lambda: not window.history.task)
        window.history.openRequested.emit(window.progress.run_id)
        self.assertIsNone(window.review.focus_face)
        window.review.fields = window.prepare.fields()
        window.review.status = dict(synthetic=True, complete=True, closed=True, records_ok=True)
        window.review.navChanged.emit()
        window.next_bundle.click()
        self.wait(window.prepare.start.isEnabled)
        self.jobs.assert_called_once()
        with patch.object(gui_prepare, "duplicate", return_value=("", "識別情報のない記録があります")):
            window.prepare.suggest(window.review.fields, window.prepare.probe["path"])
            self.wait(lambda: not window.prepare.task)
        self.assertFalse(window.prepare.start.isEnabled())
        self.jobs.assert_called_once()

    def test_own_reservation_is_the_only_excluded_acquisition(self):
        own = Path("sim_20000101_000000_000002")
        previous = Path("sim_20000101_000000_000001")
        fields = dict(project="test", box="01", book="01", bundle="01", operator="A")
        with patch.object(gui_history, "_runs", return_value=([own, previous], False)), \
                patch.object(gui_history, "_fields", return_value=fields), \
                patch.object(gui_history, "_summary", return_value="保存記録あり"):
            self.assertEqual(gui_history.duplicate(fields)[0], own.name)
            self.assertEqual(gui_history.duplicate(fields, skip_run=own.name)[0], previous.name)

    def test_cancelled_reservation_does_not_hide_the_previous_started_batch(self):
        cancelled = Path("sim_20000101_000000_000002")
        started = Path("sim_20000101_000000_000001")
        fields = dict(project="test", box="01", book="01", bundle="01", operator="A")
        with patch.object(gui_history, "_runs", return_value=([cancelled, started], False)), \
                patch.object(gui_history, "_fields", return_value=fields), \
                patch.object(gui_history, "_summary", side_effect=["開始記録なし", "保存記録あり"]):
            previous, note = gui_history.duplicate(fields)
            self.assertEqual(previous, started.name)
            self.assertIn("開始記録のない予約が 1 件", note)

    def test_changed_after_preflight_requires_explicit_refresh(self):
        window = self.demo()
        prepare = window.prepare
        snapshot = prepare.start_snapshot
        self.jobs.side_effect = gui_ops.BundleChanged("changed")
        prepare.start.click()
        self.wait(lambda: not window.job)
        self.assertEqual(self.jobs.call_args.kwargs["expected_bundle"], snapshot)
        self.assertIs(window.stack.currentWidget(), window.prepare_area)
        self.assertIn("給紙はしていません", prepare.match.text())
        self.assertIsNone(prepare.start_snapshot)
        window.show_prepare()
        prepare.start.click()
        self.jobs.assert_called_once()
        self.assertFalse(prepare.start.isEnabled())
        prepare.refresh_button.click()
        self.wait(prepare.start.isEnabled)
        self.assertEqual(prepare.start_snapshot, snapshot)
        self.jobs.assert_called_once()

    def test_change_while_confirming_cancels_the_request(self):
        window = self.device_form_stub()
        prepare = window.prepare
        self.assertEqual(window.badge.text(), "実機・準備")
        self.assertEqual(prepare.scenario.currentData(), "normal")

        def changed(*_, **__):
            prepare.start_snapshot = (prepare.probe["path"], ("other", "同じ束"))
            return True

        with patch.object(scanner_gui, "_confirm", side_effect=changed) as confirm:
            prepare.start.click()
        confirm.assert_called_once()
        self.assertFalse(prepare.start.isEnabled())
        self.assertIsNone(prepare.start_snapshot)
        self.jobs.assert_not_called()

    def test_history_requires_fresh_operator_before_new_device_batch(self):
        window = self.device_form_stub()
        original = window.prepare.fields()
        window.open_run("scan_20000101_000000_000001")
        window.review.fields, window.review.status = original, dict(complete=True)
        window.review.navChanged.emit()
        with patch.object(window.review, "release_images") as release:
            window.next_bundle.click()
        release.assert_called_once()
        self.wait(lambda: not window.prepare.task)
        self.assertEqual(window.prepare.fields(), dict(original, bundle="002", operator=""))
        self.assertFalse(window.prepare.start.isEnabled())
        self.jobs.assert_not_called()

    def test_replay_badge_and_explicit_reviewer_are_independent_of_capture_operator(self):
        window = self.device_form_stub()
        source = "scan_20000101_000000_000001"
        self.jobs.return_value = "replay_20000101_000000_000002"
        for operator in ("", "REVIEWER"):
            window.open_run(source)
            window.review.fields = window.prepare.fields()
            window.review.operator.setText(operator)
            window.review.status = dict(replay_allowed=True)
            window.review.navChanged.emit()
            with patch.object(scanner_gui, "_confirm", return_value=True), \
                    patch.object(window.review, "release_images") as release:
                window.review.replayRequested.emit(source)
            release.assert_called_once()
            self.assertEqual(window.badge.text(), "再補正・機器なし")
            self.wait(lambda: not window.job)
            self.assertEqual(self.jobs.call_args.args[0], "replay")
            self.assertNotIn("expected_bundle", self.jobs.call_args.kwargs)
            window.progress.openRequested.emit(window.progress.run_id)
            self.assertEqual(window.review.operator.text(), operator)
            self.assertEqual(window.badge.text(), "実機・閲覧中")

    def test_standalone_confirmation_requires_fresh_attendance_and_explicit_click(self):
        # Exercise only the modal widget, without a device window, scanner or driver.
        for accept in (False, True):
            seen = []

            def respond():
                dialog = self.app.activeModalWidget()
                try:
                    present = dialog.findChild(QCheckBox, "deviceAttendance")
                    start = dialog.findChild(QPushButton, "deviceConfirm")
                    seen.extend([present.isChecked(), start.isEnabled(), start.autoRepeat()])
                    present.click()
                    seen.append(start.isEnabled())
                    commit = QInputMethodEvent()
                    commit.setCommitString("確定")
                    self.app.sendEvent(dialog.focusWidget() or dialog, commit)
                    for key in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                        repeat = QKeyEvent(key, Qt.Key.Key_Space, Qt.KeyboardModifier.NoModifier, " ", True, 3)
                        self.app.sendEvent(dialog.focusWidget() or dialog, repeat)
                    seen.append(dialog.isVisible())
                    if accept:
                        QTest.mouseClick(start, Qt.MouseButton.LeftButton)
                    else:
                        QTest.keyClick(dialog.focusWidget() or dialog, Qt.Key.Key_Return)
                finally:
                    if dialog.isVisible():
                        dialog.reject()

            QTimer.singleShot(0, respond)
            answer = scanner_gui._confirm(None, "確認", "合成テスト", "A" * 64, "合成データのみ", "確認", live=True)
            self.assertEqual(seen, [False, False, False, True, True])
            self.assertEqual(answer, accept)
        self.jobs.assert_not_called()

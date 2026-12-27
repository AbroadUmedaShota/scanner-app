"""Exercise the operator screens with isolated, generated practice runs only."""
from importlib.util import find_spec
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to run the operator workflow")

with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    import fast_batch
    import gui_ops
    from gui_progress import ProgressPage
    from gui_theme import apply_theme
    from scanner_gui import MainWindow, _confirm
    import storage


class _OfflineQt(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.demo, self.records = base / "practice", base / "records"
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM="offscreen",
                                     LOCALAPPDATA=str(base), FI_DEMO_DIR=str(self.demo),
                                     FI_DATA_DIR=str(self.records)))
        for owner, name in ((gui_ops, "_launch"), (fast_batch, "LocalRing"), (fast_batch, "profiles"),
                            (subprocess, "Popen"), (QDesktopServices, "openUrl"),
                            (socket, "getaddrinfo"), (socket.socket, "connect"),
                            (socket.socket, "connect_ex"), (socket.socket, "sendto")):
            guard = self.enterContext(patch.object(owner, name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)

        self.app = QApplication.instance() or QApplication([])
        self.assertEqual(self.app.platformName(), "offscreen")
        apply_theme(self.app)

    def wait_for(self, ready):
        deadline = time.monotonic() + 30
        while True:
            self.app.processEvents()
            if ready():
                return
            if time.monotonic() > deadline:
                if self.window.prepare is None:
                    self.fail(self.window.history.notice.text())
                self.fail(f"Timed out on {self.window.stack.currentWidget().objectName()}: "
                          f"{self.prepare.storage_status.text()} {self.progress.phase.text()} "
                          f"{self.review.message.text()}")
            time.sleep(.008)


class ModeBoundaryTests(_OfflineQt):
    def setUp(self):
        super().setUp()
        for owner, name in ((gui_ops, "run_job"), (fast_batch, "run")):
            guard = self.enterContext(patch.object(owner, name, side_effect=AssertionError(name)))
            self.addCleanup(guard.assert_not_called)

    def test_library_has_no_acquisition_controls_or_jobs(self):
        self.records.mkdir()
        window = self.window = MainWindow("library")
        self.addCleanup(window.close)
        window.show()
        self.wait_for(lambda: window.history.task is None)
        self.assertIs(window.stack.currentWidget(), window.history_area)
        self.assertIsNone(window.prepare)
        self.assertFalse(window.new.isVisible())
        self.assertIsNone(window.findChild(QPushButton, "startButton"))
        self.assertTrue(window.past.isVisible())
        window.history.refresh.click()
        self.wait_for(lambda: window.history.task is None)
        self.assertEqual(window.history.count.text(), "0 件")
        self.assertFalse(window.history.open.isEnabled())
        self.assertIsNone(window.job)
        self.assertEqual(list(self.records.iterdir()), [])
        self.assertFalse(self.demo.exists())

    def test_confirmation_defaults_to_back_and_keyboard_never_approves(self):
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
            with self.subTest(key=key):
                seen = []

                def respond():
                    dialog = self.app.activeModalWidget()
                    try:
                        buttons = dialog.findChildren(QPushButton)
                        defaults = [b.text() for b in buttons if b.isDefault()]
                        QTest.keyClick(dialog.focusWidget() or dialog, key)
                        seen.append((dialog.objectName(), defaults, dialog.isVisible()))
                    finally:
                        if dialog.isVisible():
                            dialog.reject()

                # Only the modal widget runs. No device window or job is constructed.
                QTimer.singleShot(0, respond)
                approved = _confirm(None, "確認", "確認操作のテスト", "案件 DEMO　担当 TEST",
                                    "合成データのみ", "確認して給紙", live=True)
                self.assertFalse(approved)
                self.assertEqual(seen, [("deviceConfirmation", ["戻る"], False)])

    def test_error_after_full_counts_preserves_run_and_review_action(self):
        page = ProgressPage()
        self.addCleanup(page.close)
        opened = []
        page.openRequested.connect(opened.append)
        page.show()
        # Feed synthetic observations directly to the display, without a job.
        run = "sim_20000101_000000_000000"
        page.begin("live")
        page.observe(dict(run=run, phase="verifying", received=40, raw=40, png=40))
        page.finish(None, "終了記録を確認できません。")
        self.assertEqual([bar.value() for bar in page.bars.values()], [40, 40, 40])
        self.assertEqual(page.phase.text(), "処理結果不明")
        self.assertIn("再給紙せず", page.hint.text())
        self.assertIn(run, page.identity.text())
        self.assertTrue(page.review.isVisible())
        page.review.click()
        self.assertEqual(opened, [run])


class WorkflowTests(_OfflineQt):
    def setUp(self):
        super().setUp()
        self.initial_threads = set(threading.enumerate())
        self.window = MainWindow("demo")
        self.addCleanup(self.close_window)
        self.window.resize(1200, 700)
        self.window.show()
        self.prepare = self.window.prepare
        self.progress = self.window.progress
        self.review = self.window.review
        self.wait_for(self.prepare.start.isEnabled)
        self.assertEqual(Path(self.prepare.probe["path"]), self.demo)

    def close_window(self):
        window = self.window
        window.cancel.set()
        window.prepare.debounce.stop()
        # An assertion timeout must not release the sandbox during a real fsync.
        # Pump Qt through the stop acknowledgement, including queued review writes.
        while (window.job or window.prepare.task or window.history.task
               or window.progress.has_pending_work() or window.review.has_pending_work()):
            self.app.processEvents()
            time.sleep(.008)
        # A bounded batch operation can report a timeout before its writer exits.
        # Join only new Python daemon workers, excluding Qt's foreign threads.
        for worker in set(threading.enumerate()) - self.initial_threads:
            if type(worker) is threading.Thread and worker.daemon:
                worker.join()
        self.assertTrue(window.close())
        window.deleteLater()
        self.assertFalse(self.records.exists())

    def wait_for_job(self, until=None):
        """Check UI liveness separately from advancing durable I/O."""
        page = self.progress
        last_tick = last_progress = time.monotonic()
        elapsed, counts = page.elapsed.text(), (0, 0, 0)
        while self.window.job is not None:
            self.app.processEvents()
            now = time.monotonic()
            self.assertLess(now - last_tick, 5, "Progress clock stopped responding")
            if self.window.job is None:
                break
            self.assertTrue(page.timer.isActive())
            self.assertFalse(page.review.isVisible())
            self.assertFalse(self.window.new.isEnabled() or self.window.past.isEnabled())
            if page.elapsed.text() != elapsed:
                elapsed, last_tick = page.elapsed.text(), now
            current = tuple(page.bars[k].value() for k in ("received", "raw", "png"))
            self.assertTrue(all(old <= new <= current[0] <= 40 for old, new in zip(counts, current)),
                            (counts, current))
            if current != counts:
                counts, last_progress = current, now
            # A batch can require hundreds of flushes. Detect lack of progress
            # instead of imposing the widget timeout on the entire acquisition.
            self.assertLess(now - last_progress, fast_batch.WAIT_SECONDS + 15,
                            f"Stalled at {counts} during {page.phase.text()}")
            if until and until(counts):
                return
            time.sleep(.008)
        if until:
            self.fail(f"Job ended before the expected intermediate state: {page.phase.text()}")

    def start_demo(self, scenario):
        self.prepare.scenario.setCurrentIndex(self.prepare.scenario.findData(scenario))
        self.assertEqual(self.prepare.scenario.currentData(), scenario)
        run_job = gui_ops.run_job

        def unpaced(*args, **kwargs):
            return run_job(*args, **dict(kwargs, pace_demo=False))

        self.jobs = self.enterContext(patch.object(gui_ops, "run_job", side_effect=unpaced))
        self.assertTrue(self.prepare.start.isVisible())
        self.prepare.start.click()
        self.assertIs(self.window.stack.currentWidget(), self.window.progress_area)
        self.assertEqual(self.progress.mode, "demo")

    def open_result(self):
        self.wait_for_job()
        self.assertTrue(self.progress.review.isVisible(), self.progress.hint.text())
        self.progress.review.click()
        self.assertIs(self.window.stack.currentWidget(), self.review)
        self.wait_for(self.review.body.isEnabled)
        self.assertEqual(self.review.run_label.text(), self.progress.run_id)
        self.assertEqual(self.review.handoff.text(), "受渡し不可")

    def test_preflight_requires_every_field_and_creates_no_runs(self):
        self.assertIs(self.window.stack.currentWidget(), self.window.prepare_area)
        self.assertEqual(set(self.prepare.edits), {"project", "operator", "box", "book", "bundle"})
        for key, edit in self.prepare.edits.items():
            with self.subTest(field=key):
                original = edit.text()
                edit.setText("  ")
                self.assertFalse(self.prepare.start.isEnabled())
                self.prepare.refresh_button.click()
                self.wait_for(self.prepare.refresh_button.isEnabled)
                self.assertFalse(self.prepare.start.isEnabled())
                self.prepare.start.click()
                self.assertIsNone(self.window.job)
                edit.setText(original)
                self.prepare.refresh_button.click()
                self.wait_for(self.prepare.start.isEnabled)
        self.window.past.click()
        self.wait_for(lambda: self.window.history.task is None)
        self.assertEqual(self.window.history.table.rowCount(), 0)
        self.assertFalse(self.demo.exists())

    def test_pending_writes_warning_decision_and_history(self):
        gate = threading.Event()
        save = storage.save

        def slow_save(dest, face, kind, data):
            if kind == "raw" and face["n"] == 38:
                gate.wait()  # Always released by the test's finally block.
            return save(dest, face, kind, data)

        window, progress, review = self.window, self.progress, self.review
        with patch.object(storage, "save", slow_save):
            try:
                self.start_demo("warning")
                self.prepare.start.click()  # A second activation from the same form.
                self.wait_for_job(lambda counts: counts[:2] == (40, 37))
                elapsed = progress.elapsed.text()
                self.wait_for_job(lambda counts: counts[:2] == (40, 37) and progress.elapsed.text() != elapsed)
                self.jobs.assert_called_once()
                self.assertIn("保存処理中", progress.phase.text())
                self.assertIn("原画 3 面", progress.queue.text())
                self.assertFalse(progress.review.isVisible())
                self.assertFalse(window.new.isEnabled() or window.past.isEnabled())
                self.assertFalse(window.close())
                self.assertIs(window.stack.currentWidget(), window.progress_area)
            finally:
                gate.set()
            self.wait_for_job()
        self.assertEqual([progress.bars[k].value() for k in ("received", "raw", "png")], [40] * 3)
        self.assertIn("未照合", progress.phase.text())
        run = progress.run_id
        self.open_result()
        self.assertEqual(review.operator.text(), self.prepare.edits["operator"].text())
        self.assertTrue(review.only.isVisible())
        review.only.click()
        self.assertEqual([n for n, thumb in review.thumbs.items() if thumb.isEnabled()], [7, 18, 33])
        review.next_issue.click()
        self.assertEqual(review.jump.value(), 18)
        self.wait_for(review.approve.isEnabled)
        review.canvas.modes["both"].click()
        review.canvas.native_button.click()
        self.assertEqual(set(review.canvas.visible_images()), {(18, "png"), (18, "raw")})
        for key in ("raw", "png"):
            self.assertAlmostEqual(review.canvas.pixel_scale(key), 1)

        review.hold.click()
        self.assertIs(self.app.activeModalWidget(), review.dialog)
        self.assertTrue(all(w.isVisible() for w in (review.operator, review.decision, review.reason, review.save)))
        review.operator.setText("REVIEW-B")
        self.assertEqual(review.decision.currentData(), "hold")
        self.assertFalse(review.save.isEnabled())
        review.reason.setText("   ")
        self.assertFalse(review.save.isEnabled())
        review.reason.setText("傾きを再確認")
        self.assertTrue(review.save.isEnabled())
        review.save.click()
        self.wait_for(lambda: not review.is_busy())
        self.assertEqual(review.state.text(), "保留")
        self.assertEqual(review.handoff.text(), "受渡し不可")
        review.back.click()
        self.wait_for(lambda: window.history.task is None)
        self.assertIs(window.stack.currentWidget(), window.history_area)
        self.assertEqual(window.history.table.rowCount(), 1)
        self.assertEqual(window.history.table.item(0, 0).toolTip(), run)
        self.assertEqual(window.history.table.item(0, 4).text(), self.prepare.edits["operator"].text())
        window.history.open.click()
        self.assertIs(window.stack.currentWidget(), review)
        self.wait_for(review.body.isEnabled)
        self.assertEqual(review.run_label.text(), run)
        self.assertEqual(review.jump.value(), 18)
        review.form_switch.click()
        self.assertIs(self.app.activeModalWidget(), review.dialog)
        self.assertTrue(review.previous.isVisible())
        self.assertIn("REVIEW-B", review.previous.text())
        self.assertEqual(review.reason.text(), "傾きを再確認")
        self.assertEqual(review.state.text(), "保留")
        self.assertEqual(review.handoff.text(), "受渡し不可")
        review.dialog.reject()
        self.jobs.assert_called_once()

    def test_stop_waits_for_saving_and_incomplete_originals_block_replay(self):
        gate = threading.Event()
        get = gui_ops.DemoSource.get

        def pause_transfer(source, index):
            if index == 3 and not gate.wait(30):
                raise TimeoutError("No release for the paused practice transfer")
            return get(source, index)

        with patch.object(gui_ops.DemoSource, "get", pause_transfer):
            try:
                self.start_demo("normal")
                self.wait_for_job(lambda counts: counts[0] == 3)
                self.assertTrue(self.progress.stop.isVisible())
                self.progress.stop.click()
                self.assertTrue(self.window.cancel.is_set())
                self.assertFalse(self.progress.stop.isEnabled())
                self.assertFalse(self.progress.review.isVisible())
                self.assertIn("停止", self.progress.phase.text())
            finally:
                gate.set()
            self.wait_for_job()
        self.assertIn("原画未確定", self.progress.phase.text())
        self.open_result()
        self.assertTrue(0 < len(self.review.status["raw"]) < 40)
        self.assertFalse(self.review.replay.isEnabled())
        self.review.replay.click()
        self.jobs.assert_called_once()
        self.assertFalse(list(self.demo.glob("replay_*")))

    def test_missing_correction_requires_confirmation_and_separate_output(self):
        self.start_demo("missing_png")
        self.open_result()
        original = self.progress.run_id
        self.review.stats.click()
        self.assertIs(self.app.activeModalWidget(), self.review.info)
        self.assertTrue(self.review.summary.isVisible())
        self.assertIn("原画 40　補正 39", self.review.summary.text())
        self.review.info.reject()
        self.assertTrue(self.review.replay.isVisible())
        self.assertTrue(self.review.replay.isEnabled())
        for accept in (False, True):
            seen = []

            def respond():
                dialog = self.app.activeModalWidget()
                if dialog:
                    confirm = dialog.findChild(QPushButton, "replayConfirm")
                    seen.append((dialog.objectName(), bool(confirm), self.jobs.call_count))
                    if accept and confirm:
                        confirm.click()
                    else:
                        dialog.reject()

            # Answer the nested modal event loop using the actual confirmation button.
            timer = QTimer(self.window, singleShot=True)
            timer.timeout.connect(respond)
            timer.start(0)
            self.review.replay.click()
            timer.stop()
            self.assertEqual(seen, [("replayConfirmation", True, 1)])
            if not accept:
                self.assertIs(self.window.stack.currentWidget(), self.review)
                self.assertFalse(list(self.demo.glob("replay_*")))
                self.jobs.assert_called_once()
        self.assertEqual(self.progress.mode, "replay")
        self.open_result()
        self.assertEqual(self.jobs.call_count, 2)
        self.assertEqual(self.jobs.call_args.kwargs["recording"], original)
        self.assertTrue(self.progress.run_id.startswith("replay_"))
        self.assertIn("原画 40　補正 40", self.review.summary.text())
        self.assertTrue(self.review.status["complete"])
        self.assertEqual(len(list((self.demo / original / "png").glob("*.png"))), 39)

"""Offscreen plan, receipt and review views. Replace all jobs, journals and image readers."""
from importlib.util import find_spec
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to test Scan Desk")

from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QImage, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QCheckBox, QPushButton

import gui_history
import gui_ops
import gui_prepare
import gui_progress
import gui_review
from gui_theme import apply_theme
from scanner_gui import MainWindow, _confirm


RUN = "sim_20000101_000000_000001"


def _review(total, sheets=None):
    numbers = list(range(1, total + 1))
    complete = bool(total and not total % 2)
    faces = [dict(n=n, raw=True, png=True, flags={}, state="pending", at="", reason="") for n in numbers]
    return dict(run=RUN, sheets=sheets, total_faces=total, fields={}, faces=faces, last_face=1,
                revision=0, flagged=[], received=numbers, raw=numbers, png=numbers,
                closed=complete, complete=complete, records_ok=True, can_record=complete,
                confirmed=0, hold=0, rescan=0, pending_count=total, unassessed=[],
                unfinished_review=False, review_complete=False, handoff_allowed=False,
                synthetic=True, replay_allowed=False)


class ScanPlanUiTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(base),
                                     FI_DEMO_DIR=str(base / "practice"), FI_DATA_DIR=str(base / "normal")))
        launch = self.enterContext(patch.object(gui_ops, "_launch", side_effect=AssertionError("no device")))
        self.addCleanup(launch.assert_not_called)
        self.enterContext(patch.object(gui_ops, "use_demo_storage"))
        self.enterContext(patch.object(gui_ops, "use_record_storage"))
        self.jobs = self.enterContext(patch.object(gui_ops, "run_job", return_value=RUN))
        self.probe = self.enterContext(patch.object(gui_ops, "preflight", return_value=dict(
            ok=True, path=str(base / "practice"), free=100 << 30, required=1 << 30)))
        self.match = self.enterContext(patch.object(gui_prepare, "duplicate", return_value=("", gui_history.NO_MATCH)))
        self.enterContext(patch.object(gui_history, "_runs", return_value=([], False)))
        self.status = self.enterContext(patch.object(gui_review, "review_status"))
        self.save = self.enterContext(patch.object(gui_review, "record_decision"))
        self.enterContext(patch.object(gui_review, "remember_face", return_value=True))
        image = QImage(90, 130, QImage.Format_RGB32)
        image.fill(0xff719cbc)
        self.read = self.enterContext(patch.object(gui_review, "read_image", return_value=image))
        self.enterContext(patch.object(gui_progress, "read_image", return_value=image))
        self.app = QApplication.instance() or QApplication([])
        self.assertEqual(self.app.platformName(), "offscreen")
        apply_theme(self.app)
        self.window = MainWindow()
        self.addCleanup(self.shutdown)
        self.window.resize(800, 390)
        self.window.show()
        self.prepare = self.window.prepare
        self.wait(self.prepare.start.isEnabled)

    def wait(self, condition):
        deadline = time.monotonic() + 6
        self.app.processEvents()
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            QTest.qWait(5)

    def shutdown(self):
        w = self.window
        w.prepare.debounce.stop()
        w.progress.timer.stop()
        self.wait(lambda: not (w.prepare.task or w.job or w.history.task or w.review.has_pending_work()
                               or w.progress.has_pending_work()))
        self.assertTrue(w.close())
        w.deleteLater()

    @staticmethod
    def type_count(spin, text):
        spin.setFocus()
        spin.selectAll()
        if text:
            QTest.keyClicks(spin, text)
        else:
            QTest.keyClick(spin, Qt.Key_Backspace)

    def test_invalid_count_keeps_the_whole_draft_and_cannot_start(self):
        p, spin = self.prepare, self.prepare.sheet_count
        for text in ("501", "1000", "1.5", "0", "", " ", "abc"):
            with self.subTest(text=text):
                self.probe.reset_mock()
                self.type_count(spin, text)
                self.assertFalse(p.start.isEnabled())
                self.assertIsNone(p.start_snapshot)
                QTest.keyClick(spin, Qt.Key_Return)
                QTest.keyClick(spin, Qt.Key_Tab)
                self.assertFalse(spin.hasFocus())
                p.refresh_button.click()
                p.start.click()
                self.assertEqual(spin.text().removesuffix(spin.suffix()), text)
                self.assertFalse(p.count_valid() or p.start.isEnabled() or p.debounce.isActive())
                self.assertIn("1～500", p.plan_hint.text())
                self.probe.assert_not_called()
                self.type_count(spin, "20")
                p.refresh_button.click()
                self.wait(p.start.isEnabled)
                self.assertEqual(p.start_snapshot[2:], (20, None))
        self.jobs.assert_not_called()

    def test_valid_count_arrows_wheel_and_correction_to_same_prefix(self):
        p, spin = self.prepare, self.prepare.sheet_count
        self.type_count(spin, "501")
        QTest.keyClick(spin, Qt.Key_Backspace)
        self.wait(p.start.isEnabled)
        self.assertEqual(p.plan(), (50, None))
        self.type_count(spin, "500")
        QTest.keyClick(spin, Qt.Key_Down)
        self.assertEqual(spin.value(), 499)
        wheel = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, 120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        self.app.sendEvent(spin, wheel)
        self.assertEqual(spin.value(), 499)
        QTest.keyClick(spin, Qt.Key_Up)
        self.wait(p.start.isEnabled)
        self.assertEqual(p.start_snapshot[2:], (500, None))
        self.type_count(spin, "1")
        QTest.keyClick(spin, Qt.Key_Tab)
        self.wait(p.start.isEnabled)
        self.assertEqual(p.start_snapshot[2:], (1, None))

    def test_invalid_demo_load_blocks_a_late_preflight_and_page_reentry(self):
        p, spin = self.prepare, self.prepare.sheet_count
        p.all_sheets.click()
        self.type_count(spin, "50")
        p.refresh()
        # The completion callback is still queued on the UI thread.
        QTest.keyClick(spin, Qt.Key_1)
        self.wait(lambda: not p.task)
        p.hide()
        p.show()
        p.refresh_button.click()
        self.assertEqual(spin.text(), "501 枚")
        self.assertFalse(p.start.isEnabled() or p.count_valid())
        self.assertIsNone(p.start_snapshot)
        self.type_count(spin, "500")
        self.wait(p.start.isEnabled)
        self.assertEqual(p.start_snapshot[2:], (None, 500))
        self.jobs.assert_not_called()

    def test_feeder_empty_form_ignores_only_the_hidden_count(self):
        # Standalone form with a stubbed capacity probe and no job handler.
        p = gui_prepare.PreparePage("live")
        self.addCleanup(p.close)
        p.show()
        for edit in p.edits.values():
            edit.setText("TEST")
        self.type_count(p.sheet_count, "1000")
        p.all_sheets.click()
        self.wait(p.start.isEnabled)
        self.assertTrue(p.sheet_count.isHidden())
        self.assertEqual(p.start_snapshot[2:], (None, None))
        p.fixed_sheets.click()
        self.assertEqual(p.sheet_count.text(), "1000 枚")
        self.assertFalse(p.start.isEnabled() or p.count_valid())
        self.jobs.assert_not_called()

    def test_plan_changes_expire_acknowledgment_and_bind_demo_load(self):
        p = self.prepare
        self.assertEqual(p.plan(), (20, None))
        self.assertEqual((p.sheet_count.minimum(), p.sheet_count.maximum()), (1, 500))
        self.match.return_value = RUN, "同じ束"
        p.sheet_count.setValue(1)
        self.assertFalse(p.start.isEnabled())
        self.wait(p.acknowledge.isVisible)
        p.acknowledge.click()
        self.assertTrue(p.start.isEnabled())
        p.all_sheets.click()
        self.assertFalse(p.acknowledge.isChecked() or p.start.isEnabled())
        self.assertIsNone(p.start_snapshot)
        p.sheet_count.setValue(137)
        self.wait(p.acknowledge.isVisible)
        self.assertIn("開始に必要", p.space.text())
        self.assertEqual(p.plan(), (None, 137))
        self.assertIn("137", p.plan_hint.text())
        self.assertIn("すべて", self.window.device.text())
        self.probe.assert_called_with("demo", sheets=None)
        self.assertFalse(self.window.prepare_area.horizontalScrollBar().maximum())
        self.assertFalse(self.window.prepare_area.verticalScrollBar().maximum())
        p.acknowledge.click()
        p.start.click()
        self.wait(lambda: not self.window.job)
        request = self.jobs.call_args.kwargs
        self.assertIsNone(request["sheets"])
        self.assertEqual(request["loaded_sheets"], 137)
        self.assertEqual(request["expected_bundle"], (p.probe["path"], self.match.return_value, None, 137))
        self.assertNotIn("40", self.window.progress.context.text())
        p.suggest(p.fields())
        self.wait(lambda: not p.task)
        self.assertEqual(p.plan(), (None, 137))
        self.jobs.assert_called_once()

    def test_obsolete_capacity_check_cannot_enable_start(self):
        p = self.prepare
        active, release = threading.Event(), threading.Event()

        def probe(mode, *, sheets):
            if sheets == 500:
                active.set()
                release.wait(5)
            return dict(ok=sheets == 500, path="practice", free=0, required=1, reason="不足")

        self.probe.side_effect = probe
        try:
            p.sheet_count.setValue(500)
            p.refresh()
            self.assertTrue(active.wait(3))
            p.all_sheets.click()
            self.assertFalse(p.start.isEnabled())
        finally:
            release.set()
        self.wait(lambda: not p.task and not p.debounce.isActive())
        self.assertEqual(p.storage_status.text(), "不足")
        self.assertIsNone(p.start_snapshot)
        self.assertFalse(p.start.isEnabled())
        self.jobs.assert_not_called()

    def test_attendance_text_and_cancel_for_both_plans(self):
        for sheets, phrase in ((125, "125 枚だけ"), (None, "500 枚以内")):
            observed = []

            def cancel():
                modal = self.app.activeModalWidget()
                try:
                    check = modal.findChild(QCheckBox, "deviceAttendance")
                    start = modal.findChild(QPushButton, "deviceConfirm")
                    observed.extend([phrase in check.text(), check.isChecked(), start.isEnabled()])
                    check.click()
                    observed.append(start.isEnabled())
                finally:
                    modal.reject()

            QTimer.singleShot(0, cancel)
            self.assertFalse(_confirm(None, "確認", "合成テスト", "確認", "テスト", "確認", live=True, sheets=sheets))
            self.assertEqual(observed, [True, False, False, True])
        self.jobs.assert_not_called()

    def test_unknown_total_odd_stop_and_empty_job_reset(self):
        p = self.window.progress
        self.window.stack.setCurrentWidget(p)
        p.begin("demo", sheets=None)
        p.observe(dict(run=RUN, received=7, raw=7, png=7, raw_faces=[7], png_faces=[7]))
        self.wait(lambda: not p.has_pending_work())
        self.assertEqual(p.jump.maximum(), 7)
        self.assertFalse(p.jump.suffix())
        self.assertNotIn("/", p.values["raw"].text())
        self.assertEqual(p.rail.matches, list(range(1, 8)))
        self.assertNotIn(8, p.rail.thumbs)
        self.assertTrue(p.canvas.images)
        p.finish(RUN)
        self.assertIn("保留", p.phase.text())
        p.begin("demo", sheets=None)
        self.assertFalse(p.rail.matches or p.rail.thumbs or p.canvas.images or p.jump.isEnabled())
        self.assertEqual(p.jump.maximum(), 0)
        p.observe(dict(received=0, raw=0, png=0, total_faces=0))
        p.finish(RUN)
        self.assertIn("保留", p.phase.text())
        p.begin("demo", sheets=None)
        p.observe(dict(received=4, raw=4, png=4, total_faces=4))
        self.assertIn("4 / 4", p.values["raw"].text())
        p.finish(RUN)
        self.assertIn("未照合", p.phase.text())

    def test_large_job_recycles_rows_and_leaves_counts_visible(self):
        p = self.window.progress
        self.window.stack.setCurrentWidget(p)
        p.begin("demo", sheets=500)
        p.observe(dict(run=RUN, received=1000, raw=1000, png=1000, warnings=list(range(1, 1001)),
                       raw_faces=[1, 999, 1000], png_faces=[1, 999, 1000]))
        self.wait(lambda: not p.has_pending_work())
        self.assertEqual((p.jump.value(), p.jump.maximum()), (999, 1000))
        self.assertLess(len(p.rail.thumbs), 80)
        self.assertIn(1000, p.rail.thumbs)
        for label in p.values.values():
            self.assertGreaterEqual(label.width(), label.sizeHint().width())
        p.jump.setValue(1)
        self.wait(lambda: not p.has_pending_work())
        self.assertIn(1, p.rail.thumbs)
        self.assertNotIn(1000, p.rail.thumbs)
        self.assertEqual((p.width(), p.height()), (800, 333))
        p.finish(RUN)

    def open_review(self, data):
        def review(run, *, on_total, on_verified):
            on_total(data["total_faces"])
            if data["faces"]:
                on_verified(1)
            return data

        self.status.side_effect = review
        p = self.window.review
        self.window.stack.setCurrentWidget(p)
        p.open_run(RUN, operator="TEST")
        self.wait(lambda: not p.has_pending_work())
        self.assertTrue(p.body.isEnabled())
        return p

    def test_review_navigation_including_unpaired_and_empty_records(self):
        p = self.open_review(_review(1000, 500))
        self.assertIn("全1000面", p.handoff.toolTip())
        self.assertEqual(p.verification.maximum(), 1000)
        p.jump.setValue(1000)
        self.wait(lambda: not p.has_pending_work())
        self.assertEqual(p._n, 1000)
        self.assertIn(1000, p.thumbs)
        self.assertLess(self.read.call_count, 50)
        self.assertTrue(p.approve.visibleRegion().contains(p.approve.rect().center()))
        self.window.resize(1366, 768)
        self.wait(lambda: not p.has_pending_work())
        self.assertIn(1000, p.rail.visible_faces())
        self.window.resize(800, 390)
        self.wait(lambda: not p.has_pending_work())
        self.assertIn(1000, p.rail.visible_faces())
        self.open_review(_review(3))
        p.jump.setValue(3)
        p.canvas.set_layout_mode("pair")
        self.wait(lambda: not p.has_pending_work())
        self.assertNotIn(4, p.thumbs)
        self.assertEqual(p.handoff.text(), "受渡し不可")
        self.open_review(_review(0))
        self.assertFalse(p.matches or p.thumbs or p.canvas.images)
        self.assertFalse(p.approve.isEnabled() or p.jump.isEnabled())
        self.assertEqual(p.handoff.text(), "受渡し不可")
        self.assertEqual(p.verification.maximum(), 0)

    def test_last_review_uses_actual_count(self):
        data = _review(2)
        data["confirmed"] = data["pending_count"] = 1
        data["faces"][0]["state"] = "confirmed"
        data["last_face"] = 2
        p = self.open_review(data)
        p.mode.setCurrentIndex(1)
        self.save.return_value = dict(data, confirmed=2, pending_count=0, review_complete=True)
        p.approve.click()
        self.assertEqual(p.verification.maximum(), 2)
        self.assertIn("全2面", p.message.text())
        self.wait(lambda: not p.has_pending_work())
        self.save.assert_called_once()
        self.assertIn("2/2", p.totals.text())
        self.assertEqual(p.handoff.text(), "受渡し不可")

    def test_history_reports_observed_faces_separately_from_plan(self):
        folder = Path(RUN)
        for record, plan in (({}, "20 枚指定"), ({"sheets": None}, "すべて"), ({"sheets": 127}, "127 枚指定")):
            item = gui_history._counts(folder, dict(record, directory=RUN, faces=[{}] * 3))
            self.assertEqual(item, plan + "\n3 面受信")
        with patch.object(gui_history, "_metadata", return_value=dict(run=RUN, sheets=None)):
            self.assertEqual(gui_history._counts(folder, {}), "すべて\n受信不明")

"""Offline review interaction with generated pixels and a real local decision journal."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to run the review tests")

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import gui_records
import gui_review
from gui_review_rail import Rail
from gui_theme import apply_theme


class StudioReviewTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())) / "practice"
        self.enterContext(patch.dict(os.environ, FI_DEMO_DIR=str(base), FI_DATA_DIR=str(base),
                                     QT_QPA_PLATFORM="offscreen", LOCALAPPDATA=str(base.parent)))
        self.app = QApplication.instance() or QApplication([])
        self.assertEqual(self.app.platformName(), "offscreen")
        apply_theme(self.app)
        self.run = "sim_20000101_000000_000001"
        self.folder, self.journal = base / self.run, base / "reviews" / self.run
        self.folder.mkdir(parents=True)
        nums = list(range(1, 41))
        config = dict(mode="Synthetic", profile_before={"synthetic": "fixture"})
        self.manifest = dict(config, directory=self.run, source_closed_ok=True,
                             source=dict(physical_scan=False, closed=True, pending=0),
                             faces=[dict(n=n, angle_review=n in (7, 33), blank_candidate=n == 18) for n in nums],
                             side_check=dict(pairs=[dict(sheet=n, status="consistent") for n in nums[:20]]))
        for name, record in (("run", self.manifest), ("start", dict(config, run=self.run))):
            (self.folder / (name + ".json")).write_text(json.dumps(record), encoding="utf8")
        state = dict(complete=True, received=nums, raw=nums, png=nums, replay_allowed=True)
        self.enterContext(patch.object(gui_records.verify_fast, "status",
                                       side_effect=lambda _, **options: dict(state)))
        self.read = self.enterContext(patch.object(gui_review, "read_image", side_effect=self.image))
        self.enterContext(patch.object(gui_records, "read_image", side_effect=self.image))
        self.page = gui_review.ReviewPage()
        self.addCleanup(self.close)
        self.page.resize(1366, 712)
        self.page.show()

    @staticmethod
    def image(run, n, kind, expected):
        if expected["n"] != n:
            raise ValueError("Wrong manifest face")
        pixels = QImage(320, 460, QImage.Format_RGB32)
        pixels.fill(0xff000000 + n * 256 + (kind == "png"))
        return pixels

    def close(self):
        self.settle()
        self.page.close()
        self.page.deleteLater()

    def settle(self):
        deadline = time.monotonic() + 8
        self.app.processEvents()
        while self.page.has_pending_work():
            self.assertLess(time.monotonic(), deadline, self.page.message.text())
            self.app.processEvents()
            time.sleep(.004)
        self.app.processEvents()

    def open(self, focus=None):
        self.page.open_run(self.run, "Reviewer", focus)
        self.settle()
        self.assertTrue(self.page.body.isEnabled(), self.page.message.text())
        self.assertEqual(self.page._loaded, {"raw", "png"})

    def test_verification_progress_is_not_an_approval_or_a_verdict(self):
        p = self.page
        real = gui_review.review_status
        gate = threading.Event()

        def paused(run, *, on_verified, on_total=None):
            on_total(40)
            on_verified(11)
            on_verified(7)
            gate.wait(5)
            return real(run)

        with patch.object(gui_review, "review_status", side_effect=paused):
            try:
                p.open_run(self.run)
                until = time.monotonic() + 4
                while p.verification.value() != 11:
                    self.assertLess(time.monotonic(), until)
                    self.app.processEvents()
                    time.sleep(.004)
                self.assertFalse(p.body.isEnabled() or p.approve.isEnabled())
                self.assertEqual(p.handoff.text(), "受渡し不可")
                self.assertIn("11 / 40", p.message.text())
                p._verified.emit(p._generation - 1, 40)
                self.assertEqual(p.verification.value(), 11)
            finally:
                gate.set()
            self.settle()
            self.assertTrue(p.verification.isHidden())
            self.assertTrue(p.body.isEnabled())
            p._verified.emit(p._generation, 40)
            self.assertNotIn("最終確認中", p.message.text())

    def test_reopening_asks_for_reviewer_before_recording_a_decision(self):
        p = self.page
        job = dict(run=self.run, mode="demo", synthetic=True, fields={"operator": "original"})
        (self.folder / "job.json").write_text(json.dumps(job), encoding="utf8")
        p.open_run(self.run)
        self.settle()
        self.assertEqual(p.fields["operator"], "original")
        self.assertEqual(p.operator.text(), "")
        p.approve.click()
        self.assertTrue(p.dialog.isVisible())
        self.assertFalse(p.save.isEnabled())
        self.assertEqual(p.status["revision"], 0)
        p.operator.setText("reviewer")
        p.save.click()
        self.settle()
        self.assertEqual(p.status["faces"][6]["operator"], "reviewer")
        self.assertEqual(p.status["revision"], 1)

    def test_clearing_the_filter_restores_adjacent_navigation(self):
        self.open()
        p = self.page
        p.category.setCurrentIndex(p.category.findData("blank"))
        self.settle()
        self.assertEqual(p._n, 18)
        self.assertFalse(p.prev.isEnabled() or p.next.isEnabled())
        p.rail.all_button.click()
        self.assertEqual(p._n, 18)
        self.assertTrue(p.prev.isEnabled() and p.next.isEnabled())
        p.next.click()
        self.settle()
        self.assertEqual(p._n, 19)

    def test_external_revision_blocks_stale_cursor_and_clears_handoff(self):
        self.open(7)
        p = self.page
        cursor = self.journal / "cursor.json"
        first = cursor.read_bytes()
        gui_records.record_decision(self.run, 7, "hold", "other", "recheck")
        p.jump.setValue(18)
        self.settle()
        self.assertEqual(first, cursor.read_bytes())
        self.assertFalse(p.status["can_record"] or p.status["handoff_allowed"])
        self.assertIn("開き直し", p.message.text())
        self.assertFalse(p.hold.isEnabled() or p.save.isEnabled())
        self.open()
        self.assertEqual((p._n, p.status["hold"]), (7, 1))

    def test_release_images_drops_pending_decodes_without_losing_bundle_metadata(self):
        self.open()
        p = self.page
        self.assertTrue(p.canvas.visible_images())
        fields, status = p.fields, p.status
        p.release_images()
        self.settle()
        self.assertFalse(p.canvas.images or p.canvas.visible_images())
        self.assertEqual((p.fields, p.status), (fields, status))
        self.open()
        self.assertIn((7, "png"), p.canvas.visible_images())

    def test_queue_and_selection_are_independent_of_filter_and_mode(self):
        self.open()
        p = self.page
        self.assertEqual(p.jump.value(), 7)
        self.assertEqual(p.remaining.text(), "残り 3 面")
        p.jump.setValue(1)
        self.settle()
        self.assertEqual(p.approve.text(), "次の未確認へ")
        p.approve.click()
        self.settle()
        self.assertEqual((p._n, p.status["revision"]), (7, 0))
        p.only.click()
        p.category.setCurrentIndex(p.category.findData("angle"))
        self.assertEqual(p.matches, [7, 33])
        p.mode.setCurrentIndex(p.mode.findData("all"))
        self.assertEqual((p._n, p.matches, p.remaining.text()), (7, [7, 33], "絞込内 2 面"))
        p.approve.click()
        p.approve.click()
        self.settle()
        self.assertEqual((p._n, p.status["revision"]), (33, 1))
        self.assertEqual(p.matches, [33])
        self.assertEqual(p.status["confirmed"], 1)
        p.remaining.click()
        self.assertEqual(p._n, 33)
        p.mode.setCurrentIndex(p.mode.findData("exceptions"))
        p.rail.all_button.click()
        self.assertEqual(p.remaining.text(), "残り 2 面")
        p.approve.click()
        self.settle()
        self.assertEqual(p._n, 18)
        p.approve.click()
        self.settle()
        self.assertEqual((p.status["confirmed"], p.status["pending_count"]), (3, 37))
        self.assertEqual(p.remaining.text(), "残り 0 面")
        self.assertFalse(p.approve.isEnabled())
        self.assertEqual(p.handoff.text(), "受渡し不可")
        p.mode.setCurrentIndex(p.mode.findData("all"))
        self.assertEqual((p._n, p.remaining.text()), (18, "残り 37 面"))
        self.open()
        self.assertEqual((p._n, p.mode.currentData()), (18, "all"))

    def test_last_filtered_issue_keeps_the_filter_and_can_be_undone(self):
        self.open()
        p = self.page
        p.only.click()
        p.category.setCurrentIndex(p.category.findData("blank"))
        self.settle()
        self.assertEqual((p._n, p.matches), (18, [18]))
        p.list_switch.click()
        p.approve.click()
        self.settle()
        self.assertEqual((p.matches, p.category.currentData()), ([], "blank"))
        self.assertTrue(p.only.isChecked() and p.rail.isVisible())
        self.assertFalse(p.approve.isEnabled() or p.save.isEnabled() or p.canvas.isEnabled())
        self.assertTrue(p.undo.isEnabled())
        p.undo.click()
        self.settle()
        self.assertEqual((p._n, p.matches, p.status["confirmed"]), (18, [18], 0))
        self.assertTrue(p.canvas.isEnabled() and p.approve.isEnabled())

    def test_hold_reopen_undo_and_conflict_never_replace_decision_files(self):
        self.open(18)
        p = self.page
        p.hold.click()
        self.assertFalse(p.save.isEnabled())
        p.reason.setText("edge")
        p.operator.setText("Operator A")
        p.save.click()
        p.save.click()
        self.settle()
        self.assertEqual((p._n, p.status["revision"], p.status["hold"]), (18, 1, 1))
        old = self.journal / "00000001.json"
        original = old.read_bytes()
        self.open()
        self.assertEqual((p._n, p.reason.text()), (18, "edge"))
        self.assertTrue(p.undo.isHidden())
        p.form_switch.click()
        self.assertIn("Operator A", p.previous.text())
        p.decision.setCurrentIndex(p.decision.findData("rescan"))
        p.reason.clear()
        self.assertFalse(p.save.isEnabled())
        p.reason.setText("check edges")
        p.save.click()
        self.settle()
        self.assertEqual((p._n, p.status["rescan"]), (18, 1))
        p.jump.setValue(33)
        self.settle()
        # Offscreen keeps the hidden modal as the active window until activated.
        p.activateWindow()
        p.canvas.surface.setFocus()
        self.app.processEvents()
        QTest.keyClick(p.canvas.surface, Qt.Key_Z, Qt.ControlModifier)
        self.settle()
        self.assertEqual((p._n, p.status["revision"], p.reason.text()), (18, 3, "edge"))
        self.assertEqual(p.state.text(), "保留")
        self.assertEqual(old.read_bytes(), original)
        p.approve.click()
        self.settle()
        self.assertEqual(p.status["revision"], 4)
        self.assertTrue(p.undo.isEnabled())
        gui_records.record_decision(self.run, 1, "hold", "another", "check", 4)
        p.undo.click()
        self.settle()
        self.assertFalse(p.body.isEnabled())
        self.assertFalse(p.approve.isEnabled())
        self.assertIn("開き直し", p.message.text())
        self.assertEqual(p.handoff.text(), "受渡し不可")
        result = gui_records.review_status(self.run)
        self.assertEqual((result["revision"], result["faces"][0]["operator"]), (5, "another"))
        self.assertEqual(old.read_bytes(), original)
        self.assertEqual(json.loads((self.folder / "run.json").read_bytes()), self.manifest)

    def test_cursor_partner_focus_and_compact_geometry(self):
        self.open(1)
        p = self.page
        self.assertEqual(p._n, 1)
        self.assertLess(len(self.read.call_args_list), 40)
        self.assertEqual(set(p.canvas.visible_images()), {(1, "png"), (2, "png")})
        self.assertNotIn((2, "raw"), p.canvas.images)
        rect = p.canvas.visible_images()[2, "png"]
        QTest.mouseClick(p.canvas.surface, Qt.LeftButton, pos=rect.center().toPoint())
        self.settle()
        self.assertEqual(p.jump.value(), 2)
        self.assertEqual(p.canvas.images[2, "png"].pixel(0, 0), 0xff000201)
        p.jump.setValue(1)
        self.settle()
        self.open()
        self.assertEqual(p.jump.value(), 1)
        p.canvas.focus_button.click()
        self.assertFalse(p.left.isVisible())
        p.canvas.focus_button.click()
        self.assertTrue(p.left.isVisible())
        p.list_switch.click()
        p.canvas.focus_button.click()
        p.canvas.focus_button.click()
        self.assertFalse(p.left.isVisible())
        p.list_switch.click()
        p.jump.setValue(7)
        self.settle()
        for width, height in ((1366, 712), (1060, 544), (900, 400), (800, 333)):
            p.resize(width, height)
            self.settle()
            self.assertEqual((p.width(), p.height()), (width, height))
            for widget in (p.only, p.jump, p.next, p.canvas.native_button, p.verdict, p.form_switch,
                           p.hold, p.approve, p.mode, p.handoff, p.remaining, p.folder, p.replay):
                self.assertTrue(widget.visibleRegion().contains(widget.rect().center()), widget.objectName())
            self.assertGreater(p.canvas.surface.height(), 190 if height < 390 else 200)

    def test_stale_read_on_same_face_and_missing_selected_image(self):
        self.open()
        p = self.page
        entered, release = threading.Event(), threading.Event()

        def slow(run, n, kind, expected):
            if n == 18 and kind == "png" and not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError
                return self.image(run, 3, kind, dict(n=3))
            if n == 18 and kind == "png":
                raise ValueError
            return self.image(run, n, kind, expected)

        self.read.side_effect = slow
        try:
            p.jump.setValue(18)
            self.assertTrue(entered.wait(3))
            p.jump.setValue(20)
            p.jump.setValue(18)
            self.assertFalse(p.approve.isEnabled())
        finally:
            release.set()
        self.settle()
        self.assertEqual(p._n, 18)
        self.assertNotIn((18, "png"), p.canvas.images)
        self.assertEqual(p._loaded, {"raw"})
        self.assertFalse(p.approve.isEnabled())
        self.assertFalse(p.save.isEnabled())
        self.assertEqual(p.handoff.text(), "受渡し不可")
        self.assertIn("照合できません", p.message.text())

    def test_progress_rail_keeps_only_current_run_miniatures(self):
        rail = Rail(progress=True)
        self.addCleanup(rail.close)
        faces = [dict(n=n, raw=False, png=False, flags={}, state="pending") for n in range(1, 41)]
        rail.set_faces(faces)
        self.assertEqual(rail.thumbs[3].text(), "未確定")
        self.assertFalse(rail.thumbs[3].isEnabled())
        faces[2].update(raw=True, png=True)
        rail.set_faces(faces)
        rail.set_image(3, self.image(self.run, 3, "png", dict(n=3)))
        key = rail.thumbs[3].icon().cacheKey()
        faces[3].update(raw=True, flags={"warning": "要確認"})
        rail.set_faces(faces)
        self.assertEqual(rail.thumbs[3].icon().cacheKey(), key)
        rail.only.click()
        self.assertEqual(rail.matches, [4])
        rail.reset()
        self.assertTrue(rail.thumbs[3].icon().isNull())

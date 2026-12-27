"""Preview transport and input during acquisition using in-memory pages only."""
from importlib.util import find_spec
import os
import threading
import time
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to run the preview tests")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

import gui_progress
from gui_theme import apply_theme


RUN = "sim_20000101_000000_000001"
NEXT = "sim_20000101_000000_000002"


def _event(png, *, raw=None, warnings=(), run=RUN):
    if raw is None:
        raw = png
    return dict(run=run, received=max([*raw, *png], default=0), phase="saving",
                png=len(png), png_faces=list(png), raw=len(raw), raw_faces=list(raw),
                warnings=list(warnings), pending_bytes=0)


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"))
        self.app = QApplication.instance() or QApplication([])
        apply_theme(self.app)
        self.seen = []
        self.gate, self.entered = threading.Event(), threading.Event()
        self.gate.set()
        self.unreadable = set()

        def read(run, n, kind):
            self.seen.append((run, n, kind))
            self.entered.set()
            if not self.gate.wait(5) or (n, kind) in self.unreadable:
                raise ValueError("test read failed")
            img = QImage(180, 270, QImage.Format_RGB32)
            img.fill(QColor(n, 128 if run == RUN else 32, 240))
            return img

        self.enterContext(patch.object(gui_progress, "read_image", side_effect=read))
        self.page = gui_progress.ProgressPage()
        self.addCleanup(self._close)
        self.page.resize(1320, 706)
        self.page.show()
        self.page.begin("demo")
        self.app.processEvents()

    def _close(self):
        self.gate.set()
        self.page.timer.stop()
        self.page.hide()
        self.wait_idle()
        self.page.close()
        self.page.deleteLater()

    def wait_idle(self):
        limit = time.monotonic() + 6
        while True:
            self.app.processEvents()
            if not self.page.has_pending_work():
                return
            self.assertLess(time.monotonic(), limit)
            time.sleep(.005)

    def test_receipt_holes_do_not_shift_previews_and_follow_is_explicit(self):
        p = self.page
        p.observe(_event([1, 2, 4], raw=[1, 2, 3, 4], warnings=[3]))
        self.wait_idle()
        self.assertEqual(p._selected, 4)
        self.assertNotIn((RUN, 3, "png"), self.seen)
        self.assertTrue(p.rail.thumbs[3].icon().isNull())
        self.assertFalse(p.rail.thumbs[5].isEnabled())
        self.assertTrue(p._following)
        p.rail.thumbs[1].click()
        p.observe(_event([1, 2, 4, 5, 6], raw=range(1, 7), warnings=[3]))
        self.wait_idle()
        self.assertEqual(p.manual_face, 1)
        self.assertTrue(p.follow.isVisible())
        self.assertIn((1, "png"), p.canvas.visible_images())
        p.warning.click()
        p.canvas.modes["both"].click()
        self.wait_idle()
        self.assertEqual(p.manual_face, 3)
        self.assertIn((3, "raw"), p.canvas.visible_images())
        self.assertNotIn((RUN, 3, "png"), self.seen)
        p.follow.click()
        self.wait_idle()
        self.assertIsNone(p.manual_face)
        self.assertEqual((p._selected, p.canvas.mode), (5, "png"))
        p.canvas.plus.click()
        self.assertEqual(p.manual_face, 5)
        p.finish(RUN)
        self.assertEqual(p.manual_face, 5)
        self.assertTrue(p.review.isVisible())
        self.assertIn("保留", p.phase.text())
        self.assertFalse(p.follow.isVisible())

    def test_obsolete_read_cannot_replace_the_same_number_in_another_job(self):
        p = self.page
        self.gate.clear()
        p.observe(_event([1]))
        self.assertTrue(self.entered.wait(2))
        p.finish(RUN)
        p.begin("demo")
        p.observe(_event([1], run=NEXT))
        p.observe(_event([1, 2, 3], run=RUN))
        self.gate.set()
        self.wait_idle()
        self.assertEqual(p.run_id, NEXT)
        self.assertEqual(p.bars["png"].value(), 1)
        self.assertEqual(p.canvas.images[1, "png"].pixelColor(0, 0).green(), 32)
        self.assertFalse(p.rail.thumbs[2].isEnabled())

    def test_live_counts_do_not_authorize_reads_or_a_desktop_stop(self):
        p = self.page
        p.begin("live")
        p.observe(dict(run=RUN, received=40, raw=37, png=32, phase="receiving"))
        self.wait_idle()
        self.assertEqual(self.seen, [])
        self.assertFalse(p.stop.isVisible() or p.stop.isEnabled())
        self.assertIn("本体", p.hint.text())
        self.assertIn("搬送枚数不明", p.context.text())
        self.assertIn("未確認 40 面", p.context.text())
        p.updated -= 7
        p._tick()
        self.assertIn("更新なし", p.queue.text())
        p._stop()
        self.assertFalse(p.stopping)
        p.finish(None, "結果不明")
        self.assertNotIn("更新なし", p.queue.text())
        self.assertIn("結果不明", p.phase.text())
        self.assertIn("再給紙せず", p.hint.text())

    def test_replay_is_identified_and_hidden_thumbnails_are_not_decoded(self):
        p = self.page
        p.begin("replay", RUN)
        self.assertIn("再補正", p.context.text())
        self.assertIn("機器なし", p.context.text())
        p.list_switch.click()
        p.observe(_event(range(1, 41)))
        self.wait_idle()
        self.assertEqual({n for _, n, _ in self.seen}, {39, 40})
        p.list_switch.click()
        self.wait_idle()
        self.assertTrue(2 < len(self.seen) < 40)
        self.assertNotIn((RUN, 1, "png"), self.seen)
        p.rail.scroll.verticalScrollBar().setValue(0)
        self.wait_idle()
        self.assertIn((RUN, 1, "png"), self.seen)

    def test_preview_and_actions_remain_reachable_at_minimum_width(self):
        p = self.page
        p.resize(800, 333)
        p.observe(_event([1, 2, 3], warnings=[1]))
        self.wait_idle()
        p.rail.thumbs[1].click()
        self.wait_idle()
        for item in (p.jump, p.next, p.canvas.native_button, p.canvas.focus_button, p.stop,
                     p.follow, p.rail.only, p.warning, p.context, p.elapsed):
            self.assertTrue(item.visibleRegion().contains(item.rect().center()), item.objectName())
        self.assertEqual((p.width(), p.height()), (800, 333))
        p.finish(RUN)
        self.app.processEvents()
        self.assertTrue(p.review.visibleRegion().contains(p.review.rect().center()))

    def test_filter_with_no_matches_does_not_retain_old_image(self):
        p = self.page
        p.observe(_event([1, 2]))
        self.wait_idle()
        p.rail.only.click()
        self.assertIsNone(p._selected)
        self.assertFalse(p.canvas.visible_images())
        p.observe(_event([1, 2, 3], warnings=[2]))
        self.wait_idle()
        self.assertEqual(p.manual_face, 2)
        self.assertIn((2, "png"), p.canvas.visible_images())
        p.follow.click()
        self.assertTrue(p.rail.all_button.isChecked())
        self.assertEqual(p._selected, 3)

    def test_unreadable_selected_face_is_not_substituted_or_retried(self):
        p = self.page
        self.unreadable.add((3, "png"))
        p.observe(_event([1, 2, 3]))
        self.wait_idle()
        self.assertEqual(p._selected, 3)
        self.assertFalse(p.canvas.visible_images())
        self.assertIn("照合できません", p.canvas.messages[3, "png"])
        p.observe(_event([1, 2, 3, 4]))
        self.wait_idle()
        self.assertEqual(self.seen.count((RUN, 3, "png")), 1)
        p.resize(900, 400)
        self.app.processEvents()
        self.assertLessEqual(p.width(), 900)
        self.assertLessEqual(p.height(), 400)
        self.assertTrue(p.stop.isVisible())

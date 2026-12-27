"""Offline review and keyboard navigation on private, generated tiny pages."""
from contextlib import redirect_stdout
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to run the review tests")

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import fast_batch
from gui_demo import _DemoPairs
import gui_records as records
from gui_review import ReviewPage
from gui_theme import apply_theme
import storage
import verify_fast

if __package__:
    from . import test_pipeline as pipeline
else:
    import test_pipeline as pipeline


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())) / "practice"
        self.enterContext(patch.dict(os.environ, FI_DATA_DIR=str(self.base), FI_DEMO_DIR=str(self.base),
                                     QT_QPA_PLATFORM="offscreen"))
        self.enterContext(patch.object(fast_batch, "LocalRing", side_effect=AssertionError))
        self.enterContext(patch.object(fast_batch, "profiles", side_effect=AssertionError))

    def acquire(self, warnings=()):
        pages = pipeline.images(uuid.uuid4().hex)
        # Keep the white fifth face. Give the sixth a separate, unique mark.
        pages[5] = pages[5][:-3] + b"\x00\x01\x02"
        flagged = {pages[n - 1] for n in warnings}

        def correct(bmp):
            image, info = pipeline.tiny_correction(bmp)
            return image, dict(info, angle_review=bmp in flagged)

        with patch.object(fast_batch, "correct", correct), \
                patch.object(fast_batch, "SideCheck", return_value=_DemoPairs()), \
                redirect_stdout(io.StringIO()):
            self.folder = fast_batch.run("Synthetic", source=pipeline.SyntheticSource(pages))
        self.run_id = self.folder.name
        self.journal = self.base / "reviews" / self.run_id
        self.manifest = self.folder / "run.json"

    def test_history_is_separate_bound_and_conflict_checked(self):
        self.acquire()
        original = pipeline.snapshot(self.folder)
        before = records.review_status(self.run_id)
        self.assertEqual(before["flagged"], [])
        self.assertFalse(self.journal.exists())
        for n, state, operator, reason in ((True, "pending", "A", ""), (41, "confirmed", "A", ""),
                                           (2, "bad", "A", ""), (2, "confirmed", "", ""),
                                           (2, "hold", "A", "  "), (2, "rescan", "A", "")):
            with self.assertRaises(ValueError):
                records.record_decision(self.run_id, n, state, operator, reason)
        first = records.record_decision(self.run_id, 5, "hold", "A", "要照合", 0, snapshot=before)
        self.assertEqual(first["flagged"], [5])
        with self.assertRaises(ValueError):
            records.record_decision(self.run_id, 5, "confirmed", "B", expected_revision=0, snapshot=before)
        records.remember_face(self.run_id, 40)
        reopened = records.review_status(self.run_id)
        self.assertEqual(reopened["last_face"], 40)
        row = reopened["faces"][4]
        self.assertEqual((row["state"], row["reason"], row["operator"]), ("hold", "要照合", "A"))
        self.assertTrue(row["at"])
        self.assertFalse(reopened["handoff_allowed"])
        self.assertEqual(pipeline.snapshot(self.folder), original)
        (self.journal / "00000001.json").write_bytes(b"{}")
        damaged = records.review_status(self.run_id)
        self.assertFalse(damaged["records_ok"])
        self.assertFalse(damaged["can_record"])
        self.assertFalse(damaged["handoff_allowed"])

    def test_confirm_all_rechecks_batch_and_never_releases_practice(self):
        self.acquire()
        state = records.review_status(self.run_id)
        progress = []
        with patch.object(verify_fast, "status", wraps=verify_fast.status) as check:
            for n in range(1, 41):
                state = records.record_decision(self.run_id, n, "confirmed", "A", snapshot=state,
                                                on_verified=progress.append)
                self.assertEqual(check.call_count, int(n == 40))
                self.assertEqual(progress, list(range(1, 41)) if n == 40 else [])
        self.assertTrue(state["review_complete"])
        self.assertFalse(state["handoff_allowed"])
        self.assertEqual(state["confirmed"], 40)
        self.assertEqual(records.review_status(self.run_id), state)
        held = records.record_decision(self.run_id, 40, "rescan", "B", "要照合", snapshot=state)
        self.assertEqual(held["rescan"], 1)
        self.assertFalse(held["review_complete"])
        (self.folder / "png/01_front.png").unlink()
        result = records.record_decision(self.run_id, 40, "confirmed", "B", snapshot=held)
        self.assertFalse(result["complete"])
        self.assertFalse(result["handoff_allowed"])
        self.assertIn("storage", result["faces"][0]["flags"])

    def test_unflushed_hold_never_revives_the_previous_approval(self):
        self.acquire()
        state = records.review_status(self.run_id)
        for n in range(1, 41):
            state = records.record_decision(self.run_id, n, "confirmed", "A", snapshot=state)
        self.assertTrue(state["review_complete"])
        originals = pipeline.snapshot(self.folder)
        history = pipeline.snapshot(self.journal)
        with patch.object(storage.os, "fsync", side_effect=OSError("sync failed")), self.assertRaises(OSError):
            records.record_decision(self.run_id, 7, "hold", "B", "要照合", snapshot=state)
        partial = self.journal / "00000041.json.part"
        self.assertEqual(json.loads(partial.read_bytes())["state"], "hold")
        for data in (partial.read_bytes(), b""):
            partial.write_bytes(data)
            result = records.review_status(self.run_id)
            self.assertTrue(result["unfinished_review"])
            for key in ("can_record", "records_ok", "review_complete", "handoff_allowed"):
                self.assertFalse(result[key])
            with self.assertRaises(ValueError):
                records.record_decision(self.run_id, 5, "hold", "B", "再確認", snapshot=state)
            with self.assertRaises(ValueError):
                records.remember_face(self.run_id, 7)
            self.assertEqual(partial.read_bytes(), data)
        self.assertEqual(pipeline.snapshot(self.folder), originals)
        preserved = pipeline.snapshot(self.journal)
        self.assertEqual({k: preserved[k] for k in history}, history)

    def test_second_editor_during_publication_cannot_overwrite(self):
        self.acquire()
        original = records.review_status(self.run_id)
        publish = storage._publish

        def competing_editor(temp, path):
            with self.assertRaises(ValueError):
                records.record_decision(self.run_id, 8, "rescan", "B", "再確認", snapshot=original)
            return publish(temp, path)

        with patch.object(storage, "_publish", side_effect=competing_editor) as publisher:
            records.record_decision(self.run_id, 4, "hold", "A", "照合中", snapshot=original)
        publisher.assert_called_once()
        state = records.review_status(self.run_id)
        self.assertTrue(state["records_ok"])
        self.assertEqual((state["revision"], state["hold"], state["rescan"]), (1, 1, 0))
        self.assertEqual(state["faces"][3]["operator"], "A")

    def test_absent_manifest_and_unsafe_or_changed_images(self):
        self.acquire()
        for run in ("../" + self.run_id, self.run_id + "/raw", str(self.folder)):
            with self.assertRaises(ValueError):
                records.review_status(run)
        state = records.review_status(self.run_id)
        with patch.dict(os.environ, FI_DEMO_DIR=str(self.base.parent / "other")):
            with self.assertRaises(ValueError):
                records.review_status(self.run_id)
            with self.assertRaises(ValueError):
                records.read_image(self.run_id, 1, "png")
        raw = self.folder / "raw/01_front.bmp.zst"
        os.link(raw, self.base / "alias")
        with self.assertRaises(ValueError):
            records.read_image(self.run_id, 1, "raw")
        (self.base / "alias").unlink()
        png = self.folder / "png/01_front.png"
        data = png.read_bytes()
        png.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        with self.assertRaises(ValueError):
            records.record_decision(self.run_id, 1, "confirmed", "A", snapshot=state)
        png.write_bytes(data)
        self.manifest.unlink()
        active = records.review_status(self.run_id)
        self.assertFalse(active["can_record"])
        self.assertEqual(active["unassessed"], list(range(1, 41)))
        with self.assertRaises((OSError, ValueError)):
            records.record_decision(self.run_id, 1, "confirmed", "A", snapshot=state)
        self.assertFalse(self.journal.exists())

    def test_missing_correction_and_unavailable_analysis(self):
        self.acquire()
        record = pipeline.manifest(self.folder)
        record["side_check"]["failures"] = [{"face": 7}]
        self.manifest.write_text(json.dumps(record), encoding="utf8")
        (self.folder / "png/08_front.png").unlink()
        status = records.review_status(self.run_id)
        self.assertEqual(status["unassessed"], [7])
        self.assertEqual(status["flagged"], [7, 15])
        self.assertTrue(status["replay_allowed"])
        self.assertFalse(status["handoff_allowed"])
        self.assertFalse(records.read_image(self.run_id, 15, "raw").isNull())
        with self.assertRaises(ValueError):
            records.record_decision(self.run_id, 15, "confirmed", "A", snapshot=status)

    def test_filter_compare_hold_and_reopen(self):
        self.acquire((7, 18, 33))
        storage.atomic_json(self.folder / "job.json", dict(
            run=self.run_id, mode="demo", synthetic=True,
            fields=dict(project="<sample>", box="01", book="001", bundle="01", operator="A")))
        app = QApplication.instance() or QApplication([])
        apply_theme(app)
        page = ReviewPage()
        self.addCleanup(page.close)

        def settle():
            deadline = time.monotonic() + 15
            for _ in range(3):
                while page.has_pending_work():
                    app.processEvents()
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                app.processEvents()

        page.resize(1080, 470)
        page.show()
        page.open_run(self.run_id, "A")
        page.next_flagged()
        settle()
        self.assertEqual(len(page.thumbs), 40)
        self.assertEqual(page.status["flagged"], [7, 18, 33])
        self.assertEqual(page._loaded, {"raw", "png"})
        page.jump.setValue(40)
        self.assertEqual(page._n, 40)
        page.only.click()
        self.assertEqual(page.matches, [7, 18, 33])
        self.assertEqual(page._n, 7)
        page.jump.setValue(9)
        self.assertEqual(page.jump.value(), 7)
        page.next.click()
        self.assertEqual(page._n, 18)
        QTest.keyClick(page, Qt.Key_Left, Qt.AltModifier)
        self.assertEqual(page._n, 7)
        QTest.keyClick(page, Qt.Key_F8)
        self.assertEqual(page._n, 18)
        page.canvas.modes["both"].click()
        settle()
        self.assertEqual(set(page.canvas.visible_images()), {(18, "raw"), (18, "png")})
        page.canvas.native_button.click()
        for kind in ("raw", "png"):
            self.assertAlmostEqual(page.canvas.pixel_scale(kind), 1)
        page.hold.click()
        self.assertIs(app.activeModalWidget(), page.dialog)
        self.assertEqual(page.decision.currentData(), "hold")
        self.assertFalse(page.save.isEnabled())
        page.reason.setText("傾き確認")
        page.save.click()
        settle()
        self.assertEqual(page.status["hold"], 1)
        self.assertEqual(page.message.property("kind"), "success")
        self.assertFalse(page.status["handoff_allowed"])
        page.category.setCurrentIndex(page.category.findData("storage"))
        self.assertEqual(page.matches, [])
        self.assertFalse(page.save.isEnabled())
        self.assertFalse(page.canvas.isEnabled())
        self.assertFalse(page.approve.isEnabled() or page.hold.isEnabled() or page.form_switch.isEnabled())
        page.next_flagged()
        page.category.setCurrentIndex(0)
        settle()
        self.assertEqual(page._n, 18)
        page.open_run(self.run_id)
        settle()
        self.assertEqual(page.jump.value(), 18)
        page.form_switch.click()
        self.assertIs(app.activeModalWidget(), page.dialog)
        self.assertEqual(page.reason.text(), "傾き確認")
        self.assertIn("A", page.previous.text())
        self.assertEqual(page.status["revision"], 1)
        page.dialog.reject()
        page.resize(900, 394)
        settle()
        self.assertEqual(page.width(), 900)
        page.stats.click()
        settle()
        self.assertIs(app.activeModalWidget(), page.info)
        self.assertTrue(page.bundle.isVisible())
        self.assertEqual(page.bundle.textFormat(), Qt.PlainText)
        self.assertIn("&lt;sample&gt;", page.run_label.toolTip())
        self.assertIn(self.run_id, page.run_label.toolTip())
        self.assertGreaterEqual(page.summary.width(), page.summary.fontMetrics().horizontalAdvance(page.summary.text()))
        page.info.reject()
        page.form_switch.click()
        settle()
        self.assertEqual(page.save.parent(), page.decision.parent())
        self.assertTrue(page.decision.visibleRegion().contains(page.decision.rect().center()))
        self.assertTrue(page.save.visibleRegion().contains(page.save.rect().center()))
        page.dialog.reject()
        (self.folder / "png/09_back.png").unlink()
        page.open_run(self.run_id)
        settle()
        self.assertEqual(page.decision.currentData(), "hold")
        page.jump.setValue(15)
        settle()
        (self.folder / "png/08_front.png").unlink()
        page.open_run(self.run_id)
        settle()
        self.assertEqual(page.decision.currentData(), "pending")
        (self.journal / "00000002.json.part").write_bytes(b"")
        page.open_run(self.run_id)
        settle()
        self.assertIn("未確定の判定記録", page.message.text())
        self.assertFalse(page.save.isEnabled())

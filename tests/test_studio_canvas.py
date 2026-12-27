"""Generated pages only. Exercise real Qt painting and interaction without a scanner."""
from importlib.util import find_spec
import os
import unittest
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("Install the GUI requirements to run preview tests")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QWheelEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication, QWidget

from gui_canvas import Canvas
from gui_theme import apply_theme


def page(color, width=700, height=1000):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor(color))
    return image


class CanvasTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "offscreen":
            raise unittest.SkipTest("Preview tests require an offscreen application")
        apply_theme(cls.app)

    def setUp(self):
        self.canvas = c = Canvas()
        self.addCleanup(c.close)
        self.surface = c.surface
        c.resize(1156, 617)
        c.show()
        self.app.processEvents()

    def color(self, x, y):
        image = self.surface.grab().toImage()
        dpr = image.devicePixelRatioF()
        return image.pixelColor(round(x * dpr), round(y * dpr)).name()

    def drag(self, start, end):
        QTest.mousePress(self.surface, Qt.LeftButton, pos=start)
        QTest.mouseMove(self.surface, end)
        QTest.mouseRelease(self.surface, Qt.LeftButton, pos=end)

    def test_portrait_pair_order_selection_and_landscape_auto(self):
        c = self.canvas
        events = QSignalSpy(c.interacted)
        selected = QSignalSpy(c.faceRequested)
        c.begin_face(8)
        c.set_image("png", page("red"))
        self.assertEqual(c.surface.pages(), [7, 8])
        self.assertEqual(set(c.visible_images()), {(8, "png")})
        c.set_partner("png", page("blue"))
        left, right = (c.visible_images()[n, "png"] for n in (7, 8))
        self.assertLess(left.right(), right.left())
        self.assertEqual(self.color(*left.center().toTuple()), "#0000ff")
        self.assertEqual(self.color(*right.center().toTuple()), "#ff0000")
        self.assertFalse(events.count())
        QTest.mouseClick(c.surface, Qt.LeftButton, pos=left.center().toPoint())
        self.assertEqual(selected.at(0), [7])
        self.assertEqual(events.count(), 1)
        c.begin_face(7)
        for load in (c.set_image, c.set_partner):
            load("png", page("blue", 1600, 900))
        self.assertEqual(c.surface.pages(), [7])
        c.choices["pair"].trigger()
        self.assertEqual(c.surface.pages(), [7, 8])
        self.assertEqual(events.count(), 2)
        c.set_mode("both")
        self.assertFalse(c.layout_button.isEnabled())
        self.assertEqual(c.surface.pages(), [7])
        c.set_mode("png")
        self.assertEqual(c.layout_mode, "pair")
        self.assertEqual(c.surface.pages(), [7, 8])

    def test_zoom_and_pan_keep_the_decision_target_visible(self):
        c = self.canvas
        c.begin_face(2)
        c.set_image("png", page("green", 1900, 2600))
        c.set_partner("png", page("red", 1900, 2600))
        self.assertEqual(c.surface.pages(), [1, 2])
        c.native_button.click()
        self.assertEqual(set(c.visible_images()), {(2, "png")})
        self.assertFalse(c.layout_button.isEnabled())
        self.drag(QPoint(65, 215), QPoint(1100, 345))
        self.assertEqual(set(c.visible_images()), {(2, "png")})
        self.assertEqual(self.color(520, 250), "#008000")
        c.fit_button.click()
        self.assertTrue(c.layout_button.isEnabled())
        self.assertEqual(c.surface.pages(), [1, 2])

    def test_auto_threshold_resize_notifications_and_space_preview(self):
        c = self.canvas
        changes = []
        c.viewChanged.connect(lambda: changes.append((c.surface.pages(), c.surface.kind)))
        c.begin_face(9)
        c.set_image("png", page("blue"))
        # At this height a pair fits at >= 91% of single height only above 726 px.
        for width, expected in ((710, [9]), (740, [9, 10])):
            c.resize(width, 617)
            self.app.processEvents()
            self.assertEqual(changes[-1], (expected, "png"))
        count = len(changes)
        c.set_partner("png", page("red"))
        self.assertEqual(len(changes), count)
        QTest.keyPress(c.surface, Qt.Key_Space)
        self.assertEqual(changes[-1], ([9], "raw"))
        self.assertEqual(c.visible_images(), {})
        c.set_image("raw", page("green"))
        self.assertEqual(changes[-1], ([9, 10], "raw"))
        QTest.keyRelease(c.surface, Qt.Key_Space)
        self.assertEqual(changes[-1], ([9, 10], "png"))

    def test_no_stale_image_when_missing_or_reusing_a_face_number(self):
        c = self.canvas
        c.begin_face(5)
        c.set_image("png", page("blue"))
        c.set_partner("png", page("red"))
        c.set_mode("both")
        c.set_image("raw", page("green"))
        c.zoom(0)
        c.set_image("raw", QImage())
        self.assertEqual(set(c.visible_images()), {(5, "png")})
        self.assertEqual(self.color(530, 220), "#0000ff")
        self.assertEqual(self.color(40, 5), "#fff2d9")
        c.set_image("png", None)
        self.assertFalse(c.visible_images())
        c.set_image("raw", page("red"))
        self.assertEqual(set(c.visible_images()), {(5, "raw")})
        self.assertEqual(self.color(630, 220), "#ff0000")
        c.begin_face(5, "原画なし", "補正なし")
        self.assertFalse(c.visible_images())
        self.assertIsNone(c.surface.scale)
        self.assertEqual(c.mode, "both")
        c.set_mode("png")
        c.set_image("png", page("green"))
        self.assertEqual(set(c.visible_images()), {(5, "png")})
        self.assertEqual(self.color(740, 220), "#e1e6ee")

    def test_swipe_keyboard_drag_and_real_native_resolution(self):
        c = self.canvas
        c.set_image("raw", page("red", 1800, 1300))
        c.set_image("png", page("blue", 1600, 1000))
        c.modes["both"].click()
        for kind, ratio in (("raw", 1800 / 1300), ("png", 1600 / 1000)):
            rect = c.visible_images()[1, kind]
            self.assertAlmostEqual(rect.width() / rect.height(), ratio)
        c.native_button.click()
        for kind in ("raw", "png"):
            self.assertAlmostEqual(c.pixel_scale(kind), 1.)
        self.assertEqual(self.color(500, 200), "#ff0000")
        self.assertEqual(self.color(620, 200), "#0000ff")
        self.drag(QPoint(578, 282), QPoint(720, 275))
        self.assertEqual(self.color(620, 200), "#ff0000")
        QTest.keyClick(c.surface, Qt.Key_Home)
        self.assertEqual(set(c.visible_images()), {(1, "png")})
        QTest.keyClick(c.surface, Qt.Key_Right, Qt.ShiftModifier)
        self.assertAlmostEqual(c.surface.split, .1)
        QTest.keyClick(c.surface, Qt.Key_End)
        self.assertEqual(set(c.visible_images()), {(1, "raw")})
        self.assertEqual(self.color(620, 200), "#ff0000")

    def test_native_zoom_paints_individual_source_pixels(self):
        c = self.canvas
        c.set_layout_mode("single")
        source = page("black", 127, 125)
        for x in range(1, 127, 2):
            source.setPixelColor(x, 35, QColor("red"))
        c.set_image("png", source)
        QTest.keyClick(c.surface, Qt.Key_1)
        self.assertTrue(c.native_button.isChecked())
        painted = c.surface.grab().toImage()
        rect = c.visible_images()[1, "png"]
        left = round(rect.left() * painted.devicePixelRatioF())
        top = round(rect.top() * painted.devicePixelRatioF())
        for x in range(127):
            self.assertEqual(painted.pixelColor(left + x, top + 35), source.pixelColor(x, 35))
        QTest.keyClick(c.surface, Qt.Key_Minus)
        self.assertFalse(c.native_button.isChecked())

    def test_wheel_anchor_drag_and_comparison_preserve_position(self):
        c = self.canvas
        c.set_image("png", page("blue", 2400, 1400))
        c.set_image("raw", page("red", 3000, 1600))
        c.set_layout_mode("single")
        c.zoom(0)

        def rel(kind, point):
            rect = c.visible_images()[1, kind]
            return (point.x() - rect.left()) / rect.width(), (point.y() - rect.top()) / rect.height()

        def wheel(point):
            event = QWheelEvent(point, c.surface.mapToGlobal(point), QPoint(), QPoint(0, 120),
                                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
            self.app.sendEvent(c.surface, event)

        point = QPointF(425., 213.)
        before = rel("png", point)
        wheel(point)
        self.assertAlmostEqual(c.pixel_scale("png"), 1.2)
        for a, b in zip(before, rel("png", point)):
            self.assertAlmostEqual(a, b)
        original = c.visible_images()[1, "png"]
        self.drag(QPoint(158, 245), QPoint(249, 272))
        moved = c.visible_images()[1, "png"]
        self.assertAlmostEqual(moved.left() - original.left(), 91.)
        self.assertAlmostEqual(moved.top() - original.top(), 27.)
        c.modes["both"].click()
        self.assertEqual(moved, c.visible_images()[1, "png"])
        center = QPointF(c.surface.width() / 2, c.surface.height() / 2)
        for a, b in zip(rel("png", center), rel("raw", center)):
            self.assertAlmostEqual(a, b)
        self.drag(QPoint(578, 282), QPoint(358, 169))
        self.assertEqual(self.color(425, 150), "#0000ff")
        c.set_mode("png")
        self.assertEqual(moved, c.visible_images()[1, "png"])
        c.set_mode("both")
        before = rel("raw", point)
        wheel(point)
        for a, b in zip(before, rel("raw", point)):
            self.assertAlmostEqual(a, b)
        QTest.keyClick(c.surface, Qt.Key_0)
        self.assertLess(c.pixel_scale("png"), 1.)

    def test_toolbar_compact_and_focus_signals(self):
        c = self.canvas
        nav = QWidget()
        c.nav.addWidget(nav)
        focus = QSignalSpy(c.focusRequested)
        for width, height, left in ((1156, 617, 260), (850, 460, 260), (726, 322, 190)):
            nav.setFixedSize(left, 32)
            c.resize(width, height)
            self.app.processEvents()
            self.app.processEvents()
            self.assertEqual(c.width(), width)
            tabs = c.modes["png"].parentWidget()
            self.assertLess(nav.geometry().right(), tabs.geometry().left())
            self.assertLess(tabs.geometry().right(), c.layout_button.geometry().left())
            self.assertLess(c.focus_button.geometry().right(), width)
        QTest.keyClick(c.surface, Qt.Key_F)
        QTest.keyClick(c.surface, Qt.Key_Escape)
        self.assertEqual([focus.at(i) for i in range(focus.count())], [[True], [False]])

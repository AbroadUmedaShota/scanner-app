"""Synthetic in-memory checks. No scanner, saved runs or sample files required."""

import copy
import struct
import unittest
from unittest.mock import patch

import cv2 as cv
import numpy as np

import correction
from finish import detect
from side_check import SideCheck, evaluate


class CorrectionTests(unittest.TestCase):
    def test_blank_sheet_survives_four_edge_correction(self):
        # Simulate a blank sheet on a dark backing with a soft trailing edge.
        width, height = 800, 1000
        frame = np.zeros((height + 80, width + 80, 3), np.uint8)
        frame[40:-40, 40:-40] = 242
        frame[-41, 40:-40] = 180
        with patch.object(correction, "SIZE", np.array([width, height])), \
                patch.object(correction, "unpack", return_value=frame):
            image, info = correction.correct(b"")
        self.assertEqual(image.shape, (height, width, 3))
        self.assertEqual(info["angle_method"], "paper_edges")
        self.assertEqual(info["outside"], 0)
        self.assertEqual(info["contrast_pass"], [1.0] * 4)
        self.assertGreater(image[10:-10, 10:-10].min(), 200)

    def test_missing_border_requires_review(self):
        frame = np.zeros((1100, 900, 3), np.uint8)
        frame[:1000, 50:-50] = 255
        with self.assertRaises(ValueError):
            detect(frame)

    def test_angle_requires_separated_lines(self):
        page = np.full((900, 800), 255, np.uint8)
        cv.line(page, (165, 250), (635, 258), 0, 3)
        self.assertIsNone(correction.illustration_axis(page))
        cv.line(page, (165, 650), (635, 658), 0, 3)
        self.assertAlmostEqual(correction.illustration_axis(page), 0.975, delta=0.1)

    def test_lossless_color_png_with_physical_resolution(self):
        image = np.arange(12 * 16 * 3, dtype=np.uint8).reshape(12, 16, 3)
        png = correction.encode_png(image)
        self.assertIn(b"pHYs" + struct.pack(">IIB", 11811, 11811, 1), png)
        decoded = cv.imdecode(np.frombuffer(png, dtype=np.uint8), cv.IMREAD_COLOR)
        np.testing.assert_array_equal(decoded, image)


class AdvisoryTests(unittest.TestCase):
    def test_advice_does_not_change_input_or_order(self):
        pairs = [dict(sheet=i, channel="expected", shape=1, folio=1)
                 for i in range(1, 21)]
        pairs[0].update(shape=0, folio=0)
        pairs[1].update(folio=-1)
        pairs[2].update(channel="reversed", shape=0, folio=0)
        original = copy.deepcopy(pairs)
        _, rows = evaluate(pairs)
        self.assertEqual(pairs, original)
        self.assertEqual([row["sheet"] for row in rows], list(range(1, 21)))
        self.assertEqual([row["status"] for row in rows[:3]],
                         ["uncertain", "conflict", "order_review"])
        self.assertTrue(all(row["status"] == "consistent" for row in rows[3:]))

    def test_incomplete_batch_is_never_clear(self):
        check = SideCheck(folder=None)
        with self.assertRaises(ValueError):
            check.add({"n": 2})
        result = check.summary()
        self.assertTrue(result["review_required"])
        self.assertEqual(result["missing"], list(range(1, 21)))


if __name__ == "__main__":
    unittest.main()

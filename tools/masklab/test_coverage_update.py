import unittest

import coverage_update as coverage
import numpy as np


class CoverageTests(unittest.TestCase):
    def test_trail_needs_two_different_sheets_and_respects_counterexamples(self):
        a = np.array([[0, 0, 12, 40], [0, 0, 12, 60], [0, 0, 13, 255]], np.uint8)
        b = np.array([[0, 0, 12, 50], [0, 0, 13, 0]], np.uint8)
        self.assertEqual(coverage.fit([a])[1][12], 255)
        _, curve = coverage.fit([a, b])
        self.assertEqual(curve[12], 72)
        self.assertEqual(curve[13], 255)
        self.assertEqual(curve[11], 255)

    def test_trail_requires_motion_and_refit_agreement(self):
        art = np.full((320, 20, 4), (190, 178, 183, 150), np.uint8)
        art[:120] = (255, 250, 250, 255)
        art[120:140] = (20, 20, 20, 255)
        art[140:155] = (240, 130, 155, 255)
        samples = [np.array([[0, 0, 12, v]], np.uint8) for v in (50, 40)]
        weights = np.full(art.shape[:2], 100, np.uint8)
        self.assertFalse(coverage.apply(art, weights, samples, False))
        points = coverage.apply(art, weights, samples, True)
        refit = np.zeros_like(weights)
        refit[-1, :3] = [95, 105, 20]
        coverage.combine(weights, refit, points)
        np.testing.assert_array_equal(weights[-1, :3], [95, 100, 62])
        self.assertTrue((weights[:155] == 100).all())
        art[40:, :, 3] = 150
        art[140:155, :, 3] = 255
        self.assertFalse(coverage.apply(art, weights, samples, True))

    def test_flat_fade_preserves_rim_and_ignores_conflicting_labels(self):
        art = np.full((40, 40, 4), (240, 155, 160, 255), np.uint8)
        art[:5] = (255, 255, 255, 255)
        art[5, :, 3] = 160
        before = np.full((40, 40), 220, np.uint8)
        after = before.copy()
        after[6:] = 128
        samples = coverage.examples(art, art[:, :, 3] > 0, before, after)
        self.assertEqual(samples, [(240, 155, 160, 128)])
        rows = np.array(samples, np.uint8)
        weights = before.copy()
        weights[-1, 0] = 80
        coverage.apply(art, weights, [rows, rows + [0, 0, 0, 1]], True)
        self.assertEqual(weights[-1, 1], 220)
        coverage.apply(art, weights, [rows], False)
        self.assertEqual(weights[-1, 0], 80)
        self.assertEqual(weights[-1, 1], 132)
        np.testing.assert_array_equal(weights[:6], before[:6])
        after[6, 0] = 140
        self.assertFalse(coverage.examples(art, art[:, :, 3] > 0, before, after))

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model
import numpy as np
import spill_update


class SpillTests(unittest.TestCase):
    def setUp(self):
        self.art = np.full((8, 8, 4), (63, 57, 62, 252), np.uint8)
        self.mask = np.zeros((8, 8), np.uint8)
        self.mask[3, 3:5] = 5
        self.examples = [np.array([[62, 56, 61, 242, 0], [63, 57, 61, 250, 0]], np.uint8)]

    def points(self):
        return spill_update.candidates(self.art, self.mask, None, self.examples)

    def test_refit_can_veto_the_entire_mark(self):
        revised = self.mask.copy()
        revised[3, 4] = 17
        points = self.points()
        self.assertEqual(len(points), 1)
        spill_update.combine(self.mask, revised, points)
        self.assertEqual(self.mask.sum(), 10)
        revised[3, 4] = 7
        spill_update.combine(self.mask, revised, points)
        self.assertFalse(self.mask.any())

    def test_skip_fabric_and_padding_and_rejected_regions(self):
        self.assertFalse(spill_update.candidates(self.art, self.mask, self.mask > 0, self.examples))
        self.art[3, 1] = [120, 65, 80, 255]
        self.assertFalse(self.points())
        self.art[3, 1, 3] = 0
        self.assertTrue(self.points())
        self.art[3, 3:5, 3] = 0
        self.assertFalse(self.points())

    def test_skip_weak_or_conflicting_evidence_and_larger_components(self):
        self.mask[3, 1:3] = 1
        self.assertFalse(self.points())
        self.mask[3, 1:3] = 0
        self.examples.append(np.array([[63, 57, 62, 250, 1]], np.uint8))
        self.assertFalse(self.points())
        self.examples = [self.examples[0][:1]]
        self.assertFalse(self.points())

    def test_holdout_and_distinct_weights_at_all_three_stages(self):
        key = model.fingerprint(self.art)
        keys = (key, "other")
        with tempfile.TemporaryDirectory() as folder:
            old, new, target = (Path(folder) / name for name in ("old.npz", "new.npz", "guard.npz"))
            for version, path in [(5, old), (4, new)]:
                data = {}
                for i, k in enumerate(keys):
                    for prefix in ("", "edges_", "motion_"):
                        data[prefix + k] = np.array([version + 10 * i])
                    data["regions_" + k] = np.array([i])
                    if version == 5:
                        data["prior_" + k] = data["prior_edges_" + k] = np.array([3 + 10 * i])
                        data["ink_" + k] = np.full((1, 23), i, np.uint8)
                np.savez(
                    path,
                    version=version,
                    holdout="same",
                    records=json.dumps(dict.fromkeys(keys, version)),
                    **data,
                )
            rows = {k: np.full((1, 23), i, np.uint8) for i, k in enumerate(keys)}
            with self.assertRaisesRegex(ValueError, "exactly"):
                spill_update.pack(old, new, target, {})
            spill_update.pack(old, new, target, rows)
            samples, ink = [], {}
            with (
                patch.object(model, "fit") as pixel,
                patch.object(model.edges, "fit") as edge,
                patch.object(model.motion, "fit") as motion,
            ):
                for options, value, blur in [
                    ({"ink_targets": ink, "spill_samples": samples}, 13, 15),
                    ({"ink_refit": True}, 15, 15),
                    ({}, 14, 14),
                ]:
                    model.load_model(target, self.art, lambda _: None, True, **options)
                    for fn in (pixel, edge):
                        np.testing.assert_array_equal(fn.call_args.args[0], [[value]])
                    np.testing.assert_array_equal(motion.call_args.args[0], [[blur]])
            np.testing.assert_array_equal(samples, np.ones((1, 1, 5)))
            self.assertEqual(list(ink.values()), [1])

            # A coverage update must retain both older predictors for independent review.
            latest, packed = Path(folder) / "latest.npz", Path(folder) / "v7.npz"
            with np.load(new) as fresh:
                data = dict(fresh)
            data["records"] = json.dumps(dict.fromkeys(keys, 7))
            for i, k in enumerate(keys):
                for prefix in ("", "edges_", "motion_"):
                    data[prefix + k] = np.array([7 + 10 * i])
            np.savez(latest, **data)
            examples = {k: np.array([[0, 0, 9, i]], np.uint8) for i, k in enumerate(keys)}
            spill_update.pack(target, latest, packed, examples, coverage=True)
            coverage = []
            with (
                patch.object(model, "fit") as pixel,
                patch.object(model.edges, "fit") as edge,
                patch.object(model.motion, "fit") as motion,
            ):
                for options, value, blur in [
                    ({"ink_targets": {}, "coverage_samples": coverage}, 13, 15),
                    ({"ink_refit": True}, 15, 15),
                    ({}, 17, 17),
                ]:
                    model.load_model(packed, self.art, lambda _: None, True, **options)
                    for fn in (pixel, edge):
                        np.testing.assert_array_equal(fn.call_args.args[0], [[value]])
                    np.testing.assert_array_equal(motion.call_args.args[0], [[blur]])
            np.testing.assert_array_equal(coverage, [examples["other"]])

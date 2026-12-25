import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ink_update
import model
import numpy as np


class InkUpdateTests(unittest.TestCase):
    def setUp(self):
        self.art = np.full((3, 3, 4), (10, 5, 4, 255), np.uint8)
        self.island = np.ones((3, 3), bool)
        self.before = np.zeros((3, 3), np.uint8)
        self.before[1, 1] = 70
        self.after = self.before.copy()
        self.after[1, 1] = 76

    def rows(self):
        return ink_update.examples(self.art, self.island, self.before, self.after)

    def test_signatures_ignore_separate_components_and_abstain_on_conflict(self):
        self.island[0, 1] = False
        rows = self.rows()
        self.art[0, 1] = [200, 40, 20, 100]
        np.testing.assert_array_equal(self.rows(), rows)
        self.after[1, 1] = 64
        self.assertEqual(ink_update.fit([rows, self.rows(), rows]), {})
        self.art[1, 0, 3] = 120
        self.assertEqual(len(ink_update.fit([rows, self.rows()])), 2)

    def test_expansion_requires_review_and_partial_coverage(self):
        targets = ink_update.fit([self.rows()])

        def supported(style):
            return list(ink_update.supported(self.art, self.island, self.before, targets, style))

        self.assertEqual(supported(None), [])
        self.assertEqual(supported("outline"), [])
        self.assertEqual(supported("feather"), [(1, 1, 76)])
        self.assertEqual(supported("preserve"), [(1, 1, 76)])
        self.before[1, 1] = 80
        self.assertEqual(supported(None), [])
        self.art[0, 0, 0] = 90
        targets = ink_update.fit([self.rows()])
        self.assertEqual(supported(None), [])
        self.art[0, 1, 0] = 64
        targets = ink_update.fit([self.rows()])
        self.assertEqual(supported(None), [(1, 1, 76)])
        for weight in (0, 255):
            self.before[1, 1] = weight
            self.assertEqual(supported("feather"), [])

    def test_only_supported_changes_in_the_reviewed_direction(self):
        prior = np.full((1, 5), 70, np.uint8)
        refit = np.array([[0, 85, 72, 65, 0]], np.uint8)
        ink_update.combine(prior, refit, [(0, 0, 75), (0, 1, 74), (0, 2, 80), (0, 3, 68)])
        self.assertEqual(prior.tolist(), [[70, 74, 72, 68, 70]])

    def test_both_fits_and_the_lookup_exclude_current_artwork(self):
        with tempfile.TemporaryDirectory() as folder:
            prior, refit, target = [Path(folder) / (name + ".npz") for name in ("a", "b", "c")]
            key = model.fingerprint(self.art)
            samples = {key: self.rows()}
            self.art[1, 1, 0] = 17
            samples["other"] = self.rows()
            self.art[1, 1, 0] = 10
            for index, path in enumerate((prior, refit)):
                data = {}
                for i, k in enumerate(samples):
                    data[k] = data["edges_" + k] = np.array([10 * i + index])
                    data["motion_" + k] = data["regions_" + k] = np.array([])
                np.savez(
                    path,
                    version=7,
                    holdout="same",
                    records=json.dumps(dict.fromkeys(samples, index)),
                    model="",
                    edge_model="",
                    motion_model="",
                    **data,
                )
            with self.assertRaisesRegex(ValueError, "exactly"):
                ink_update.pack(prior, refit, target, {key: samples[key]})
            ink_update.pack(prior, refit, target, samples)
            targets = {}
            with patch.object(model, "fit") as pixel, patch.object(model.edges, "fit") as edge:
                for lookup, expected in ((targets, 10), (None, 11)):
                    model.load_model(
                        target,
                        self.art,
                        lambda _: None,
                        False,
                        refine_motion=False,
                        ink_targets=lookup,
                    )
                    for fn in (pixel, edge):
                        np.testing.assert_array_equal(fn.call_args.args[0], [[expected]])
            self.assertEqual(targets, ink_update.fit([samples["other"]]))

            # Guarded v7 prior or refit must be rejected so guard arrays are never silently dropped.
            guarded_prior = target.parent / "guarded-prior.npz"
            with np.load(prior, allow_pickle=False) as saved:
                np.savez(guarded_prior, **{k: saved[k] for k in saved.files}, anchor_model="")
            with self.assertRaisesRegex(ValueError, "plain version 7"):
                ink_update.pack(guarded_prior, refit, target.parent / "repacked-prior.npz", samples)
            with self.assertRaisesRegex(ValueError, "plain version 7"):
                ink_update.pack(prior, target, target.parent / "repacked-refit.npz", samples)

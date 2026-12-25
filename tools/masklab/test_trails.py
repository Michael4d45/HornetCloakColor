import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model
import numpy as np
import trails


class TrailTests(unittest.TestCase):
    def setUp(self):
        self.art = np.full((320, 20, 4), (190, 178, 183, 150), np.uint8)
        self.art[:120] = (255, 250, 250, 255)
        self.art[120:140] = (20, 20, 20, 255)
        self.art[140:155] = (240, 130, 155, 255)
        self.weights = np.full(self.art.shape[:2], 100, np.uint8)

    def test_both_directions_and_vetoes(self):
        x = np.tile([190, 178, 183, 150, 12, 7, 5, 12], (8, 1)).astype(np.float32)
        x[2, 3] = 16  # Quantized fringe
        x[3, 7] = 6  # Sharp crossing
        x[4, 5] = 1  # Highlight
        x[5, 6] = -1  # Unfamiliar hue
        w = np.full(8, 100, np.uint8)
        votes = np.tile([20, 190, 20, 20, 20, 20, 20, 103], (3, 1))
        votes[0, 6] = 90  # Too much disagreement
        np.testing.assert_array_equal(trails.blend(w, x, votes[:2]), w)
        result = trails.blend(w, x, votes)
        self.assertTrue(20 < result[0] < 100 < result[1] < 190)
        np.testing.assert_array_equal(result[2:], w[2:])

    def test_training_and_application_stay_in_the_streak(self):
        self.assertIsNone(trails.train(self.art, self.weights, 1))
        self.art[230:270] = (202, 178, 183, 150)
        self.weights[230:270] = 210
        self.weights[270:] = 20
        self.art[270:] = (185, 178, 183, 150)
        text = trails.train(self.art, self.weights, 1)
        self.assertTrue(text)
        prediction = np.zeros_like(self.weights)
        trails.refine(self.art, prediction, [text] * 3, 1)
        self.assertFalse(prediction[:140].any())
        self.assertGreater(prediction[250, 10], 150)

    def test_neighbors_outside_sprite_do_not_change_features(self):
        isolated = self.art[:, :, 3] > 0
        isolated[:, 10:] = False
        _, x = trails.features(self.art, isolated)
        self.art[:, 10:] = (255, 0, 255, 255)
        _, updated = trails.features(self.art, isolated)
        np.testing.assert_array_equal(x, updated)

    def test_sheet_and_alias_excluded_and_refinement_switches_respected(self):
        key = model.fingerprint(self.art)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.npz"
            keys = [key, "b", "c", "d"]
            data = {prefix + k: np.array([1]) for k in keys for prefix in ("", "edges_", "motion_")}
            data.update({"trail_" + k: k for k in keys})
            np.savez(path, version=7, records=json.dumps(dict.fromkeys(keys)), **data)
            with (
                patch.object(model, "fit"),
                patch.object(model.edges, "fit"),
                patch.object(model.motion, "fit"),
            ):
                for options in [{}, {"refine_edges": False}, {"refine_motion": False}]:
                    votes = []
                    model.load_model(
                        path, self.art.copy(), lambda _: None, False, trail_models=votes, **options
                    )
                    self.assertEqual(votes, [] if options else keys[1:])

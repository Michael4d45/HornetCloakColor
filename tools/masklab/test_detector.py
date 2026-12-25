import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import detector
import model
import numpy as np
from PIL import Image


class DetectorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "a-original.png"
        self.index = self.root / "absent.json"
        self.art = np.full((35, 66, 4), [200, 65, 72, 240], np.uint8)
        self.art[:32, :32, 3] = 0
        self.mask = np.zeros(self.art.shape[:2], np.uint8)

    def test_missing_cloth_scored_without_using_reference_and_transparent_padding_ignored(self):
        coords, x, _, _ = detector.regions(self.src, self.art, self.mask, index=self.index)
        expected = np.full_like(self.mask, 255)
        coords2, x2, losses, _ = detector.regions(
            self.src, self.art, self.mask, expected, index=self.index
        )
        np.testing.assert_array_equal(x, x2)
        self.assertEqual(coords, coords2)
        self.assertNotIn((0, 0), coords)
        self.assertIn((2, 1), coords)
        self.assertTrue((losses > 0).all())
        self.assertTrue((x[:, 5] > 0).all())

    def test_animation_locations_are_mapped_into_the_correct_tile(self):
        peaks = {(1, 0): (22, "Test", 0, 1)}
        with patch.object(detector, "temporal", return_value=peaks):
            coords, x, _, _ = detector.regions(self.src, self.art, self.mask)
        self.assertEqual(x[coords.index((1, 0)), -1], 22)
        self.assertEqual(int((x[:, -1] > 0).sum()), 1)

    def test_train_excludes_aliases_and_reserved_sheets_and_scores_independently(self):
        history = self.root / "old"
        history.mkdir()
        targets = []
        for k in [0, 1, 2, 3, 4, 5, 6, 0]:
            path = self.root / f"{len(targets)}-original.png"
            targets.append(path)
            art = self.art.copy()
            art[0, 33, 0] += k
            Image.fromarray(art).save(path)
            Image.fromarray(255 - self.mask).save(model.mask_path(path))
            Image.fromarray(self.mask).save(history / model.mask_path(path).name)
        holdout = detector.Holdout()
        holdout.keys.add(model.fingerprint(model.read_pair(targets[1])[0]))
        out = self.root / "detector.npz"
        with patch.object(detector, "Holdout", return_value=holdout):
            report = detector.train(
                [history], target=out, sheets=self.root, index=self.index, progress=lambda _: None
            )
        self.assertEqual(report["sheets"], 6)
        key = model.fingerprint(self.art)
        with np.load(out) as arc:
            folds = json.loads(str(arc["assignments"]))
            self.assertNotIn(model.fingerprint(model.read_pair(targets[1])[0]), folds)
            self.assertIn(key, folds)
        ranking = detector.rank(targets[-1], self.art, self.mask, target=out, index=self.index)
        self.assertEqual(len(ranking), 5)
        self.assertIn([64, 32, 66, 35], [r["box"] for r in ranking])
        with patch.object(detector.lgb, "Booster") as booster:
            booster.return_value.predict.return_value = np.ones(5)
            with np.load(out) as arc:
                for art, fold in [
                    (self.art, folds[key]),
                    (np.roll(self.art, 1, axis=0), detector.FOLDS),
                ]:
                    detector.rank(self.src, art, self.mask, target=out, index=self.index)
                    booster.assert_called_with(model_str=str(arc[f"model_{fold}"]))

    def test_scanning_new_sheet_never_needs_a_saved_mask(self):
        row = {"box": [32, 0, 64, 32], "score": 5, "cue": "ink"}
        result = model.Review(self.src, "Test", self.art, None, self.mask, False, None, [])
        with (
            patch.object(detector, "MODEL", self.index),
            patch.object(detector, "rank", return_value=[row]) as rank,
            patch.object(model, "review", return_value=result),
        ):
            self.index.touch()
            path = detector.scan(self.root / "Test.npz", self.src, work=self.root)
            rank.assert_called_once()
            self.assertNotIn("saved", json.loads(path.read_text()))
            self.assertTrue((path.parent / "prediction-001.png").exists())
            self.assertFalse(model.mask_path(self.src).exists())

    def test_agreement_and_disagreement_are_separate_from_scores(self):
        proposal = self.mask.copy()
        proposal[32, 34] = 35
        result = model.Review(self.src, "Test", self.art, self.mask, proposal, False, None, [])
        with (
            patch.object(detector, "MODEL", self.index),
            patch.object(
                detector,
                "rank",
                side_effect=lambda *_: [
                    {"box": [32, 0, 64, 32], "score": 5},
                    {"box": [32, 32, 64, 35], "score": 3},
                ],
            ),
        ):
            self.index.touch()
            detector.inspect(result, lambda _: None)
        for risk in (result.saved_risks, result.prediction_risks):
            self.assertEqual([r["disagreement"] for r in risk], [0, 1])
            self.assertEqual([r["score"] for r in risk], [5, 3])

    def test_copy_uses_exact_highlighted_box(self):
        from ui import Desk

        desk = Desk.__new__(Desk)
        desk.index = 0
        desk.result = Mock(proposal=255 - self.mask)
        desk.draft = self.mask.copy()
        desk.busy = False
        desk.changes = Mock()
        desk.changes.get.return_value = "Prediction risk"
        desk.risks = {"Prediction risk": [{"box": [32, 0, 64, 32]}]}
        desk.draw = desk.remember = Mock()
        desk.copy_region(True)
        self.assertEqual(int(desk.draft.sum()), 32 * 32 * 255)

    def test_regions_512px_seam_matches_full_image_and_drops_constant_density_column(self):
        # Place masked cloak pixels on left of x=512 seam and unmasked red cloth on right of x=512 seam.
        art = np.zeros((32, 544, 4), np.uint8)
        art[8:24, 504:520] = [200, 60, 70, 255]
        mask = np.zeros((32, 544), np.uint8)
        mask[8:24, 504:512] = 255

        coords, x, _, _ = detector.regions(self.src, art, mask, index=self.index)
        # 45 base + 13 non-trivial densities + 14 nbr_mean + 14 nbr_max + 1 motion = 87
        self.assertEqual(x.shape[1], 87)

        full_base = detector.features(art, mask).reshape(1, 17, 45)
        for tx, ty in coords:
            row = x[coords.index((tx, ty)), :45]
            np.testing.assert_allclose(row, full_base[ty, tx], atol=1e-5)

        # Tile (16, 0) starts at x=512; near_cloak (feature 44) must see the cloak across the 512px seam.
        right_tile = x[coords.index((16, 0)), :45]
        self.assertGreater(float(right_tile[44]), 0.0)

    def test_rank_preserves_unclipped_ranking_logit_order(self):
        out = self.root / "detector.npz"
        np.savez(
            out,
            version=detector.VERSION,
            holdout=detector.Holdout().version,
            assignments=json.dumps({}),
            model_5="stub",
        )
        # Scores above 10 would have collapsed to identical exp(10) previously.
        raw_logits = np.array([12.0, 25.0, 18.0, -20.0, 14.0], dtype=np.float64)
        with patch.object(detector.lgb, "Booster") as booster:
            booster.return_value.predict.return_value = raw_logits
            ranking = detector.rank(self.src, self.art, self.mask, target=out, index=self.index)
        self.assertEqual([r["score"] for r in ranking], [25.0, 18.0, 14.0, 12.0, -20.0])

    def test_inspect_skips_incompatible_v2_detector_without_discarding_prediction(self):
        v2 = self.root / "detector_v2.npz"
        np.savez(
            v2,
            version=2,
            holdout=detector.Holdout().version,
            assignments=json.dumps({}),
            model_5="stub",
        )
        proposal = np.full_like(self.mask, 128)
        result = model.Review(self.src, "Test", self.art, self.mask, proposal, False, None, [])
        messages = []
        with patch.object(detector, "MODEL", v2):
            out = detector.inspect(result, messages.append)
        self.assertIs(out, result)
        self.assertIsNone(result.prediction_risks)
        self.assertIsNone(result.saved_risks)
        np.testing.assert_array_equal(result.proposal, proposal)
        self.assertTrue(any("Skipping error ranking" in m for m in messages))

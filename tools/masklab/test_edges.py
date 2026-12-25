import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import edges
import numpy as np
from model import build, edge_errors, mask_path, review
from PIL import Image
from regions import segment
from review import stage


class EdgeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.profile = self.root / "model.npz"

    def pair(self, name, offset, soft=True):
        src = self.root / f"{name}-original.png"
        pixels = np.zeros((64, 96, 4), np.uint8)
        pixels[4:, :] = [30, 30, 30, 255]
        pixels[12:52, 24:68] = [121, 64, 75, 255]
        pixels[12:52, 22:24] = [72, 42, 48, 110]
        mask = np.zeros((64, 96), np.uint8)
        mask[12:52, 24:68] = 255
        if soft:
            mask[12:52, 22:24] = 152
        mask[0, 0] = 123
        Image.fromarray(np.roll(pixels, offset, axis=1)).save(src)
        Image.fromarray(np.roll(mask, offset, axis=1)).save(mask_path(src))
        return src

    def test_exclusion_includes_edge_model_and_duplicates(self):
        a = self.pair("a", 0)
        alias = self.pair("alias", 0)
        b = self.pair("b", 1, soft=False)
        records = build(self.profile, [a, alias, b], quiet)
        self.assertEqual(len(records), 2)
        # The only soft examples belong to the excluded sheet.
        self.assertIsNone(review(self.profile, alias, quiet).coarse)
        result = review(self.profile, b, quiet)
        self.assertIsNotNone(result.coarse)
        self.assertEqual(result.proposal[0, 1], 123)
        self.assertTrue(result.edge_tiles)
        self.assertTrue((result.proposal[20:40, 23:25] > 50).all())
        plain = review(self.profile, b, quiet, refine_edges=False)
        np.testing.assert_array_equal(result.coarse, plain.proposal)
        self.assertIsNone(plain.coarse)
        # Changing the mask on disk cannot change the held-out predictions.
        mask_path(b).unlink()
        without = review(self.profile, b, quiet)
        np.testing.assert_array_equal(result.proposal[4:], without.proposal[4:])

    def test_unseen_sheet_uses_trained_expert_and_stages_for_review(self):
        build(self.profile, [self.pair("a", 0), self.pair("b", 1)], quiet)
        source = self.pair("new", 3)
        mask_path(source).unlink()
        result = review(self.profile, source, quiet)
        self.assertFalse(result.held_out)
        self.assertIsNone(result.errors)
        self.assertIsNotNone(result.coarse)
        self.assertFalse(result.proposal[:4].any())
        folder = stage(result, work=self.root)
        self.assertTrue((folder / "coarse.png").is_file())
        report = json.loads((folder / "review.json").read_text())
        self.assertTrue(report["edge_model_active"])
        self.assertTrue(report["edge_tiles_xy"])
        self.assertFalse(mask_path(source).exists())

    def test_legacy_profile_uses_original_model(self):
        a = self.pair("old", 0)
        build(self.profile, [a], quiet)
        with np.load(self.profile) as data:
            legacy = {k: data[k] for k in data.files if not k.startswith("edge")}
        legacy["version"] = 2
        for k in json.loads(str(legacy["records"])):
            arr = legacy["regions_" + k]
            legacy["regions_" + k] = np.column_stack([arr[:, :48], arr[:, -1]])
        np.savez(self.profile, **legacy)
        result = review(self.profile, self.pair("b", 1), quiet)
        self.assertIsNone(result.coarse)
        self.assertIsNone(result.edge_tiles)

    def test_edge_context_has_no_block_seam(self):
        a = np.random.default_rng(4).integers(0, 256, (60, 660, 4), dtype=np.uint8)
        x, y = np.array([512, 513, 638]), np.array([0, 39, 59])
        start = 512 - edges.HALO
        np.testing.assert_array_equal(
            edges.features(a, y, x), edges.features(a[:, start:], y, x - start)
        )

    def test_local_routing_does_not_multiply_alpha_or_write_padding(self):
        a = np.zeros((10, 20, 4), np.uint8)
        a[1:, :] = [125, 61, 70, 60]
        base = np.zeros(a.shape[:2], np.uint8)
        base[1:, 3:6] = 255
        expert = Mock()
        expert.predict.side_effect = lambda batch, **_: np.full(len(batch), 0.5)
        refined = edges.refine(expert, a, base, 1)
        self.assertIn(refined[3, 4], (127, 128))
        self.assertFalse(refined[:, 9:].any())
        self.assertFalse(refined[0].any())
        self.assertEqual(base[3, 4], 255)

    def test_stroke_routing_separates_faint_bridges_and_avoids_white(self):
        y, x = np.mgrid[:100, :220]
        radius = np.hypot(x - 50, y - 50)
        rgba = np.zeros((100, 220, 4), np.uint8)
        rgba[(radius > 20) & (radius < 40)] = [202, 150, 162, 255]
        rgba[(radius > 35) & (radius < 40)] = 255
        rgba[42:58, 42:58] = [50, 50, 50, 180]
        rgba[40:60, 120:210] = 255
        rgba[45:50, 120:210] = [240, 178, 190, 255]
        rgba[50, 90:120] = [227, 172, 182, 3]
        proposal = np.zeros(rgba.shape[:2], np.uint8)
        veto = np.ones_like(proposal, bool)
        veto[:, 120:] = False
        self.assertEqual(edges.route_effects(rgba, proposal, veto), (1, 0))
        self.assertFalse(veto[50, 80])
        self.assertGreater(proposal[50, 80], 230)
        self.assertEqual(proposal[50, 88], 0)
        self.assertTrue(veto[50, 50])
        self.assertTrue(veto[47, 160])
        self.assertFalse(proposal[rgba[:, :, 3] == 0].any())

    def test_washed_out_attack_preserves_white_and_other_sprites(self):
        a = np.zeros((70, 80, 4), np.uint8)
        a[5:65, 5:75] = [188, 144, 144, 255]
        a[5:17, 5:75] = 255
        a[27:47, 27:47] = 0
        a[31:39, 31:39] = [121, 65, 74, 255]
        a[50, 15, 3] = 24
        prediction = np.zeros(a.shape[:2], np.uint8)
        prediction[18:32, 6:74] = 186
        prediction[a[:, :, 3] == 0] = 0
        prediction[35, 35] = 70
        prediction[8, 7] = 55
        veto = np.ones_like(prediction, bool)
        self.assertEqual(edges.route_effects(a, prediction, veto), (0, 1))
        self.assertEqual(prediction[55, 55], 255)
        self.assertEqual(prediction[8, 7], 0)
        self.assertEqual(prediction[35, 35], 70)
        self.assertTrue(0 < prediction[50, 15] < 255)
        self.assertTrue(veto.all())
        covered = prediction.copy()
        self.assertEqual(edges.route_effects(a, prediction, veto), (0, 0))
        np.testing.assert_array_equal(prediction, covered)
        self.assertFalse(prediction[a[:, :, 3] == 0].any())

    def test_flash_requires_cloth_evidence_and_rejects_translucent_or_violet_effects(self):
        a = np.zeros((60, 70, 4), np.uint8)
        for color, weight in (
            ([103, 51, 51, 255], 0),
            ([103, 51, 51, 140], 160),
            ([175, 146, 164, 255], 160),
        ):
            a[:] = color
            a[:10] = 255
            prediction = np.full(a.shape[:2], weight, np.uint8)
            self.assertEqual(edges.route_effects(a, prediction, None), (0, 0))
            self.assertTrue((prediction == weight).all())

    def test_spill_suppression_keeps_dark_folds_and_existing_padding(self):
        a = np.full((12, 24, 4), [3, 3, 3, 255], np.uint8)
        a[:, 2:4] = [45, 33, 27, 255]
        a[0] = 0
        a[8, 8] = [110, 65, 79, 115]
        mask = np.full(a.shape[:2], 22, np.uint8)
        mask[5, 20] = 255
        mask[7, 2] = 210
        edges.suppress_spill(a, mask)
        self.assertTrue((mask[0] == 22).all())
        self.assertLess(mask[4, 2], 5)
        self.assertLess(mask[4, 11], 5)
        self.assertEqual(mask[8, 8], 22)
        self.assertEqual(mask[5, 20], 255)
        self.assertEqual(mask[5, 19], 22)
        self.assertEqual(mask[7, 2], 210)

    def test_fabric_needs_visible_support_and_confident_color(self):
        rgba = np.full((9, 31, 4), [120, 61, 75, 255], np.uint8)
        proposal = np.full((9, 31), 220, np.uint8)
        rgba[:, :7, 3] = 0
        rgba[4, 3, 3] = 255  # A single visible red speck in hidden red RGB.
        rgba[4, 9, 3] = 60
        rgba[4, 12] = [205, 140, 164, 255]
        rgba[4, 15] = [130, 72, 65, 255]
        proposal[4, 19:22] = [0, 190, 255]
        edges.calibrate_fabric(rgba, proposal)
        self.assertTrue((proposal[:, :7] == 220).all())
        self.assertEqual(proposal[4, [9, 12, 15]].tolist(), [220] * 3)
        self.assertEqual(proposal[4, 19:22].tolist(), [0, 190, 255])
        self.assertGreater(proposal[4, 26], 220)
        self.assertLess(proposal[4, 26], 255)

    def test_neutral_spill_and_dark_folds_use_different_context(self):
        rgba = np.full((9, 29, 4), [2, 2, 2, 255], np.uint8)
        rgba[:, :5] = [28, 28, 28, 255]
        rgba[:, 14:18] = [110, 50, 75, 255]
        rgba[4, 22] = [2, 2, 2, 85]
        rgba[4, 26] = [16, 11, 12, 255]
        proposal = np.full((9, 29), 50, np.uint8)
        proposal[4, 1:4] = [0, 180, 255]
        proposal[4, 26] = 242
        edges.calibrate_fabric(rgba, proposal)
        self.assertEqual(proposal[4, 1:4].tolist(), [0, 132, 255])
        self.assertEqual(proposal[4, 5], 0)
        self.assertEqual(proposal[4, 13], 50)
        self.assertEqual(proposal[4, 22], 0)
        self.assertTrue(194 <= proposal[4, 26] < 242)

    def test_calibration_is_bounded_and_never_seeds_coverage(self):
        rng = np.random.default_rng(7)
        rgba = rng.integers(0, 256, (100, 100, 4), dtype=np.uint8)
        mask = rng.integers(0, 256, (100, 100), dtype=np.uint8)
        old = mask.copy()
        edges.calibrate_fabric(rgba, mask)
        protected = (old == 0) | (old == 255) | (rgba[:, :, 3] == 0)
        np.testing.assert_array_equal(mask[protected], old[protected])
        self.assertLessEqual(np.abs(mask.astype(int) - old).max(), 64)
        empty = np.zeros_like(mask)
        edges.calibrate_fabric(rgba, empty)
        self.assertFalse(empty.any())

    def test_palette_guard_distinguishes_saturated_props(self):
        a = np.zeros((60, 128, 4), np.uint8)
        a[:50, :50] = [130, 45, 55, 255]
        a[:50, 70:120] = [121, 64, 75, 255]
        a[:15, 70:120] = 255
        regions = segment(a, detailed=True)
        rejected = regions.rejected(np.array([0.99, 0.01]))
        self.assertTrue(rejected[25, 25])
        self.assertFalse(rejected[25, 95])

    def test_error_regions_skip_hidden_pixels_and_empty_groups(self):
        mask = np.array([[0, 80, 255, 0]], np.uint8)
        alpha = np.array([[0, 100, 255, 255]], np.uint8)
        proposal = np.array([[255, 60, 255, 10]], np.uint8)
        self.assertEqual(
            edge_errors(mask, proposal, alpha),
            {"edge_mae": 10, "soft_mae": 20, "translucent_mae": 20},
        )
        self.assertIsNone(edge_errors(mask, proposal, alpha * 0)["edge_mae"])


def quiet(_):
    pass

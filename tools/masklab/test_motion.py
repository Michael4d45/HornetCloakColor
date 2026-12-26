import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import colors
import model
import motion
import numpy as np
from PIL import Image
from review import stage


class MotionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = self.root / "motion.npz"
        self.a = np.zeros((68, 84, 4), np.uint8)
        self.a[2:66, 2:82] = [4, 4, 4, 255]
        self.a[2:23, 2:82] = [248, 248, 248, 255]
        # A broad streak with a red-green gradient and different opacities.
        self.a[25:62, 5:78] = [115, 60, 68, 154]
        self.a[25:62, 5:78, 0] = 90 + np.arange(73)
        self.a[28:45, 5:78, 3] = 255
        self.mask = np.zeros(self.a.shape[:2], np.uint8)
        self.mask[25:62, 5:78] = 255
        self.mask[55:62, 5:78] = 118
        self.mask[0] = 123

    def pair(self, name, a):
        src = self.root / (name + "-original.png")
        Image.fromarray(a).save(src)
        Image.fromarray(self.mask).save(model.mask_path(src))
        return src

    def test_uses_pigment_gradient_and_skips_violet_and_crisp_poses(self):
        self.assertEqual(len(list(motion.candidates(self.a))), 1)
        crisp = self.a.copy()
        crisp[25:62, 5:78, 0] = 110
        self.assertFalse(list(motion.candidates(crisp)))
        violet = self.a.copy()
        violet[25:62, 5:78, 2] = 202
        self.assertFalse(list(motion.candidates(violet)))
        self.assertIsNone(motion.fit([motion.sample(crisp, self.mask, 0)], 1))

    def test_mixed_flash_and_flat_fill_are_protected(self):
        flash = self.a.copy()
        flash[25:62, 5:78, 0] += 80
        flash[25:62, 5:78, 1:3] += 80
        flash[25:62, 5:25, :3] = [0, 0, 0]
        self.assertTrue(list(motion.candidates(flash, training=True)))
        self.assertFalse(list(motion.candidates(flash)))
        flat = self.a.copy()
        flat[25:62, 5:45] = [120, 60, 68, 180]
        self.assertTrue(list(motion.candidates(flat, training=True)))
        self.assertFalse(list(motion.candidates(flat)))

    def test_no_support_no_recolor_and_protected_ink(self):
        expert = Mock()
        expert.predict.side_effect = lambda x, **_: np.ones(len(x))
        base = np.zeros_like(self.mask)
        self.assertEqual(motion.refine(expert, self.a, base, 1), 0)
        base[35:45, 32:42] = 255
        self.a[34, 40] = [235, 209, 217, 255]
        self.a[34, 39] = [100, 50, 43, 255]
        self.assertEqual(motion.refine(expert, self.a, base, 1), 1)
        self.assertEqual(base[34, 40], 0)
        self.assertEqual(base[34, 39], 0)
        self.assertTrue((base[35:45, 32:42] == 255).all())
        self.assertTrue(0 < base[34, 35] < 255)
        self.assertFalse(base[:25].any())
        self.assertFalse(base[:, 70:].any())

    def test_directional_features_ignore_other_islands_and_padding(self):
        island = self.a[:, :, 3] > 0
        island[25:36, 20:28] = False
        changed = self.a.copy()
        changed[~island] = [255, 0, 40, 255]
        y, x = np.nonzero(island)
        np.testing.assert_array_equal(
            motion.features(self.a, island, y, x), motion.features(changed, island, y, x)
        )

    def test_refit_excludes_alias_and_respects_refinement_flags(self):
        src = self.pair("blur", self.a)
        alias = self.pair("copy", self.a)
        crisp = self.a.copy()
        crisp[25:62, 5:78, 0] = 110
        sharp = self.pair("sharp", crisp)

        def quiet(_):
            pass

        model.build(self.profile, [src, alias, sharp], quiet)
        with np.load(self.profile) as saved:
            self.assertEqual(int(saved["version"]), 7)
            self.assertTrue(str(saved["motion_model"]))
        # Profiles older than version 7 are rejected cleanly.
        legacy = self.root / "legacy.npz"
        np.savez(legacy, version=4, records="{}")
        with self.assertRaisesRegex(ValueError, "Rebuild"):
            model.load_model(legacy, self.a, quiet, True)
        held = model.review(self.profile, alias, quiet)
        self.assertTrue(held.held_out)
        self.assertFalse(held.motion_active)
        fresh = self.a.copy()
        fresh[5, 6, 0] = 244
        new = self.pair("fresh", fresh)
        res = model.review(self.profile, new, quiet)
        self.assertTrue(res.motion_active)
        self.assertEqual(res.motion_count, 1)
        self.assertTrue((res.proposal[0] == 123).all())
        model.mask_path(new).unlink()
        unlabeled = model.review(self.profile, new, quiet)
        np.testing.assert_array_equal(res.proposal[1:], unlabeled.proposal[1:])
        self.assertFalse(model.review(self.profile, new, quiet, refine_edges=False).motion_active)
        bypass = model.review(self.profile, new, quiet, refine_motion=False)
        self.assertFalse(bypass.motion_active)


class ColorTests(unittest.TestCase):
    def test_shader_extremes_and_alpha(self):
        rgba = np.array([[[100, 50, 60, 255], [255, 255, 255, 0], [200, 100, 120, 128]]], np.uint8)
        for color, full, clamped in (
            ("White", [138] * 3, [255] * 3),
            ("Black", [18] * 3, [36] * 3),
            ("Green", [69, 138, 69], [127.5, 255, 127.5]),
            ("Blue", [69, 69, 138], [127.5, 127.5, 255]),
        ):
            delta = colors.tint_delta(rgba, color)[0]
            np.testing.assert_allclose(delta[0], np.array(full) - rgba[0, 0, :3], atol=1e-4)
            np.testing.assert_allclose(delta[1], 0)
            np.testing.assert_allclose(
                delta[2], (np.array(clamped) - rgba[0, 2, :3]) * 128 / 255, atol=1e-4
            )

    def test_shader_unmixes_white_overlay(self):
        # Pure white stays neutral across all recolors; red cloak under 50% white
        # overlay preserves the white light in Black without keeping red bleed.
        rgba = np.array([[[220, 220, 220, 255], [190, 150, 150, 255]]], np.uint8)
        for color in colors.CHECKS:
            delta = colors.tint_delta(rgba, color)[0]
            np.testing.assert_allclose(delta[0], [0, 0, 0], atol=1e-4)
        black = rgba[0, 1, :3] + colors.tint_delta(rgba, "Black")[0, 1]
        self.assertAlmostEqual(black[0], black[1], places=3)
        self.assertAlmostEqual(black[1], black[2], places=3)
        self.assertGreater(black[0], 100)
        green = rgba[0, 1, :3] + colors.tint_delta(rgba, "Green")[0, 1]
        self.assertGreater(green[1], green[0] + 35)
        self.assertAlmostEqual(green[0], green[2], places=3)

    def test_impacts_equal_the_strongest_tint_delta_channel(self):
        rng = np.random.default_rng(0)
        # Longer than one internal run, with gray ties, each strongest channel and every alpha.
        pixels = rng.integers(0, 256, (40_001, 4), np.uint8)
        pixels[:256, :3] = np.arange(256)[:, None]
        pixels[256:512, 3] = np.arange(256)
        for dtype in (np.uint8, np.int16, np.int64, np.float32):
            weights = rng.integers(0, 256, len(pixels)).astype(dtype)
            for count in (0, 1, len(pixels)):
                part, scale = pixels[:count], weights[:count]
                actual = colors.impacts(part, scale)
                self.assertEqual(tuple(actual), colors.CHECKS)
                for color, values in actual.items():
                    delta = np.abs(colors.tint_delta(part[None], color)[0])
                    expected = delta.max(axis=1) * scale / 255
                    self.assertEqual(values.dtype, expected.dtype)
                    np.testing.assert_array_equal(values, expected)

    def test_ranks_isolated_visible_regions_and_handles_new_sheets(self):
        a = np.zeros((35, 42, 4), np.uint8)
        a[:, :35] = [200, 100, 100, 10]
        a[1:34, 1:34] = 0
        a[14:18, 14:18] = [255, 130, 130, 255]
        ref = np.zeros(a.shape[:2], np.uint8)
        proposal = np.full_like(ref, 255)
        rows = colors.rank(a, ref, proposal)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["box"], [14, 14, 18, 18])
        self.assertEqual(rows[0]["color"], "Black")
        self.assertAlmostEqual(rows[0]["mean"]["Black"], 255 * 0.82, places=4)
        self.assertEqual(colors.rank(a, ref, ref), [])
        result = model.Review(Path("test.png"), "test", a, None, proposal, False, None, [])
        result.color_checks = colors.rank(a, None, proposal)
        with tempfile.TemporaryDirectory() as tmp:
            path = stage(result, work=Path(tmp))
            report = json.loads((path / "review.json").read_text())
            self.assertEqual(report["color_ranking"], "review_priority")
            self.assertEqual(len(report["color_checks"]), 2)
            self.assertTrue((path / "colors.png").exists())

import json
import tempfile
import unittest
from pathlib import Path

import edges
import numpy as np
from feedback import apply_feedback, decisions, identity, ink_decisions
from model import Review, mask_path, read_pair
from PIL import Image
from triage import prepare, resolve


class TriageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registry = self.root / "decisions.json"
        self.source = self.root / "a-original.png"
        a = np.zeros((32, 64, 4), np.uint8)
        # The outer component's rectangle contains a separate cloak.
        a[1:31, 1:31] = [134, 42, 53, 255]
        a[4:28, 4:28] = 0
        a[12:18, 12:18] = [126, 61, 70, 151]
        m = np.zeros(a.shape[:2], np.uint8)
        m[12:18, 12:18] = 90
        m[0, 0] = 151
        z = np.full_like(m, 223)
        z[12, 12] = 50
        Image.fromarray(a).save(self.source)
        Image.fromarray(m).save(mask_path(self.source))
        self.result = Review(self.source, "test", a, m, z, True, None, [])

    def queue(self, mode="all"):
        self.path = prepare(self.result, work=self.root, mode=mode)
        self.data = json.loads(self.path.read_text())
        return self.data["items"]

    def apply(self, write=True):
        self.path.write_text(json.dumps(self.data))
        return resolve(self.path, write=write, work=self.root, registry=self.registry)

    def test_color_queue_keeps_review_decisions_and_isolates_islands(self):
        first, second = self.queue("colors")
        self.assertEqual(first["box"], [1, 1, 31, 31])
        self.assertEqual(second["box"], [12, 12, 18, 18])
        self.assertTrue((self.path.parent / "page-001.colors.png").is_file())
        self.assertEqual(self.apply(False)["changed_pixels"], 0)

    def test_decisions_are_explicit_and_separate_overlapping_boxes(self):
        outside, inside = self.queue()
        self.assertTrue((self.path.parent / "page-001.png").is_file())
        outside.update(decision="exclude", note="Gear")
        inside.update(decision="extend", note="Missed cloth")
        report = self.apply(False)
        self.assertEqual(report["changed_pixels"], 35)
        self.assertFalse(self.registry.exists())
        np.testing.assert_array_equal(read_pair(self.source)[1], self.result.old)
        report = self.apply()
        self.assertTrue((Path(report["backup"]) / "before.png").exists())
        saved = read_pair(self.source)[1]
        self.assertEqual(saved[12, 12], 90)
        self.assertEqual(saved[15, 15], 223)
        self.assertEqual(saved[0, 0], 151)
        self.assertEqual(saved[1, 1], 0)
        self.assertTrue((self.path.parent / "receipt.json").exists())
        with self.assertRaisesRegex(ValueError, "changed"):
            self.apply()

    def test_matching_requires_exact_sprite_and_ignores_position_and_neighbors(self):
        (item,) = self.queue("empty")
        item.update(decision="exclude", note="Gear")
        self.apply()
        moved = np.roll(self.result.rgba, 32, axis=1)
        moved[12, 44, 1] += 1
        veto, hits = apply_feedback(moved, self.result.proposal, None, self.registry)
        self.assertEqual(hits, 1)
        self.assertTrue(veto[1, 33])
        self.assertFalse(veto[12, 44])
        moved[1, 33, 0] += 1
        self.assertEqual(
            apply_feedback(moved, self.result.proposal, None, self.registry), (None, 0)
        )

    def test_ink_style_changes_future_refinement_without_veto_or_mask_edit(self):
        _, item = self.queue()
        item.update(decision="ink-preserve", note="Dark interior seam")
        self.assertEqual(self.apply(False)["ink_styles"], 1)
        self.assertFalse(self.registry.exists())
        self.assertEqual(self.apply()["changed_pixels"], 0)
        np.testing.assert_array_equal(read_pair(self.source)[1], self.result.old)
        styles = ink_decisions(decisions(self.registry), "test")
        self.assertEqual(styles[tuple(item["size"])][item["sprite"]], "preserve")
        self.assertFalse(ink_decisions(decisions(self.registry), "different"))
        self.assertEqual(
            apply_feedback(self.result.rgba, self.result.proposal, None, self.registry), (None, 0)
        )
        item.update(decision="accept")
        self.apply()
        self.assertEqual(ink_decisions(decisions(self.registry), "test"), styles)

    def test_feather_decision_is_scoped_to_reviewed_art_and_profile(self):
        _, item = self.queue()
        item.update(decision="ink-feather", note="Soft seam beside a thin ink line")
        self.assertEqual(self.apply()["changed_pixels"], 0)
        known = decisions(self.registry)
        styles = ink_decisions(known, "test")
        self.assertEqual(styles[tuple(item["size"])][item["sprite"]], "feather")
        self.assertEqual(ink_decisions(known, "another"), {})
        np.testing.assert_array_equal(read_pair(self.source)[1], self.result.old)

    def test_reviewed_ink_cannot_overwrite_a_filter_decision(self):
        (item,) = self.queue("empty")
        item.update(decision="exclude", note="Gear")
        self.apply()
        item.update(decision="ink-outline")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.apply()

    def test_reviewed_stroke_recovers_missing_prediction_only_on_matched_art(self):
        rgba = self.result.rgba.copy()
        rgba[1, 1] = 255
        patch = rgba[1:31, 1:31]
        island = patch[:, :, 3] > 0
        island[11:17, 11:17] = False
        record = {"size": [30, 30, int(island.sum())], "stroke": True}
        self.registry.write_text(json.dumps({identity(patch, island): record}))
        empty = np.zeros_like(self.result.old)
        rejected = np.ones_like(empty, dtype=bool)
        for refine in (False, True):
            moved = np.roll(rgba, 32, axis=1)
            proposal = empty.copy()
            veto, hits = apply_feedback(
                moved, proposal, rejected.copy(), self.registry, refine_edges=refine
            )
            self.assertEqual(hits, int(refine))
            self.assertEqual(proposal[2, 34], 255 if refine else 0)
            self.assertEqual(veto[2, 34], not refine)
            self.assertEqual(proposal[1, 33], 0)
            self.assertTrue(veto[12, 44])
            self.assertEqual(proposal[12, 44], 0)
        rgba[1, 1, 0] -= 1
        self.assertEqual(apply_feedback(rgba, empty, None, self.registry), (None, 0))
        self.assertFalse(empty.any())

    def test_retain_only_restores_unfiltered_predictions(self):
        raw = self.result.proposal.copy()
        self.result.unfiltered = raw
        self.result.proposal[12:18, 12:18] = 0
        (item,) = self.queue("translucent")
        item.update(decision="retain", note="Cloth behind another sprite")
        self.assertEqual(self.apply()["retained"], 1)
        veto, hits = apply_feedback(self.result.rgba, raw, np.ones(raw.shape, bool), self.registry)
        self.assertEqual(hits, 1)
        self.assertFalse(veto[15, 15])
        self.assertTrue(veto[1, 1])
        np.testing.assert_array_equal(read_pair(self.source)[1], self.result.old)
        Image.new("L", (64, 32)).save(self.path.parent / "unfiltered.png")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.apply()

    def test_partial_exclusion_in_merged_sprite_protects_existing_pixels(self):
        mask = self.result.old.copy()
        mask[1, 1] = 255
        self.result.old = mask
        Image.fromarray(mask).save(mask_path(self.source))
        outside, _ = self.queue()
        outside.update(decision="exclude", rect=[0, 0, 30, 10], note="Wrong side")
        with self.assertRaisesRegex(ValueError, "saved mask"):
            self.apply()
        outside.update(rect=[0, 20, 30, 30], note="Other character")
        self.apply()
        veto, hits = apply_feedback(self.result.rgba, self.result.proposal, None, self.registry)
        self.assertEqual(hits, 1)
        self.assertTrue(veto[28, 1])
        self.assertFalse(veto[1, 1])
        self.assertFalse(veto[15, 15])

    def test_pending_and_invalid_cases_never_apply(self):
        outside, inside = self.queue()
        self.assertEqual(self.apply()["changed_pixels"], 0)
        outside.update(decision="exclude", note="Gear")
        inside.update(decision="exclude", note="Has cloak")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.registry.exists())
        inside.update(decision="accept", note="")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(self.registry.exists())

    def test_stale_preview_and_new_sheet_guard(self):
        (inside,) = self.queue("translucent")
        inside.update(decision="accept", note="Cloth")
        Image.new("L", (64, 32)).save(self.path.parent / "prediction.png")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.apply()
        mask_path(self.source).unlink()
        self.result.old = None
        self.queue()[0].update(decision="accept", note="Incomplete")
        with self.assertRaises(ValueError):
            self.apply()
        self.assertFalse(mask_path(self.source).exists())

    def test_faint_ring_and_filled_spin_preserve_white(self):
        y, x = np.mgrid[:100, :100]
        radius = np.hypot(x - 50, y - 50)
        rgba = np.zeros((100, 100, 4), np.uint8)
        rgba[(radius > 22) & (radius < 45)] = [223, 203, 213, 255]
        rgba[(radius >= 36) & (radius < 45)] = 255
        for occupied in (False, True):
            if occupied:
                rgba[radius <= 22] = [121, 62, 73, 255]
            z = np.zeros(radius.shape, np.uint8)
            self.assertEqual(edges.route_effects(rgba, z, None), (1, 0))
            self.assertGreater(z[50, 80], 100)
            self.assertEqual(z[50, 90], 0)
        rgba[44:56, 81:93] = [45, 20, 30, 255]
        self.assertEqual(edges.route_effects(rgba, z, None), (0, 0))

    def test_cross_session_exclude_and_retain_cannot_overwrite_conflicting_decisions(self):
        # 1. Existing retain cannot be overwritten by exclude.
        raw = self.result.proposal.copy()
        self.result.unfiltered = raw
        self.result.proposal[12:18, 12:18] = 0
        (item,) = self.queue("translucent")
        item.update(decision="retain", note="Saved cloth")
        self.apply()

        # Simulate a second session where an empty sprite with the same identity is excluded
        # (keep non-zero padding pixel [0, 0] so read_pair treats the mask file as reviewed).
        self.result.proposal = raw.copy()
        empty_inside = np.zeros_like(self.result.old)
        empty_inside[0, 0] = 151
        self.result.old = empty_inside
        Image.fromarray(empty_inside).save(mask_path(self.source))
        _, inside = self.queue()
        inside.update(decision="exclude", note="Try overwrite retain")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.apply()

        # 2. Existing exclude cannot be overwritten by retain.
        self.registry.unlink()
        outside, _ = self.queue()
        outside.update(decision="exclude", note="Gear")
        self.apply()

        # Simulate a later session trying to retain the excluded sprite.
        mask = np.zeros_like(self.result.old)
        mask[1, 1] = 200
        self.result.old = mask
        Image.fromarray(mask).save(mask_path(self.source))
        self.result.unfiltered = raw.copy()
        self.result.proposal = raw.copy()
        self.result.proposal[1:31, 1:31] = 0
        (outside2,) = self.queue()
        outside2.update(decision="retain", note="Try overwrite exclude")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            self.apply()

    def test_colors_tint_delta_honors_arbitrary_tuple_channels_and_platform_addressables(self):
        from unittest.mock import patch
        import animation_index
        import colors

        rgba = np.array([[[200, 50, 50, 255]]], dtype=np.uint8)
        with patch.dict(colors.PRESETS, {"Magenta": (1.5, 1, (0, 2))}):
            delta = colors.tint_delta(rgba, "Magenta")[0, 0]
        # Channels 0 and 2 should be peak (200), channel 1 should be lowered -> delta[2] > 0, delta[1] <= 0.
        self.assertGreater(float(delta[2]), 50.0)
        self.assertLessEqual(float(delta[1]), 0.0)

        for plat in ("StandaloneLinux64", "StandaloneOSX"):
            data = self.root / plat
            bundle = data / "StreamingAssets" / "aa" / plat / "herodynamic_assets_all.bundle"
            bundle.parent.mkdir(parents=True)
            bundle.write_bytes(b"")
            self.assertEqual(animation_index._addressables_root(data), bundle.parent)

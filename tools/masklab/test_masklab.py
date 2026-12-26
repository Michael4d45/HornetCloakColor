import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import colors
import numpy as np
from feedback import identity
from model import (
    TILE,
    _rank_tiles,
    build,
    compare,
    edge_errors,
    features,
    fingerprint,
    mask_path,
    profile_path,
    read_pair,
    review,
    review_tiles,
    tint_delta,
    tint_tiles,
)
from PIL import Image
from regions import detect, segment, sprite_at
from review import approve, stage


def quiet(_):
    pass


class MaskLabTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.profile = profile_path("test", self.root)
        self.rgba = np.full((48, 72, 4), [80, 80, 80, 255], dtype=np.uint8)
        self.rgba[10:38, 12:56, :3] = [150, 40, 65]
        self.rgba[:5, :, 3] = 0
        self.mask = np.zeros((48, 72), np.uint8)
        self.mask[10:38, 12:56] = 255
        self.a = self.pair("a")
        self.b = self.pair("b", 1)

    def pair(self, name, shift=0):
        source = self.root / (name + "-original.png")
        Image.fromarray(np.roll(self.rgba, shift, axis=1)).save(source)
        Image.fromarray(np.roll(self.mask, shift, axis=1)).save(mask_path(source))
        return source

    def test_reviewed_ink_requires_profile_art_and_enabled_feedback(self):
        art = np.full((48, 72, 4), [3, 3, 3, 255], np.uint8)
        art[:10] = 255
        art[16:40, 10:42] = [120, 60, 70, 255]
        art[16, 15] = [5, 3, 3, 255]
        Image.fromarray(art).save(self.a)
        island = art[:, :, 3] > 0
        entry = {"size": [48, 72, 48 * 72], "ink": {"test": {"style": "preserve"}}}
        base = np.zeros(island.shape, np.uint8)
        base[16:40, 10:42] = 255
        base[16, 15] = 14
        with (
            patch("model.decisions", return_value={identity(art, island): entry}),
            patch("model.load_model", return_value=(None, False, [], object(), None)),
            patch("model.predict", return_value=base),
            patch("edges.refine", side_effect=lambda *args: base.copy()),
            patch("edges.suppress_spill"),
            patch("edges.calibrate_fabric"),
        ):
            matched = review(self.profile, self.a, quiet)
            self.assertEqual(matched.reviewed_matches, 1)
            self.assertEqual(matched.proposal[16, 15], 14)
            for result in (
                review(self.profile, self.a, quiet, use_decisions=False),
                review(self.profile, self.a, quiet, filter_regions=False),
                review(self.root / "other.npz", self.a, quiet),
            ):
                self.assertEqual(result.reviewed_matches, 0)
                self.assertEqual(result.proposal[16, 15], 0)
            art[0, 0, 1] -= 1
            Image.fromarray(art).save(self.a)
            self.assertEqual(review(self.profile, self.a, quiet).reviewed_matches, 0)

    def test_proposal_only_review_matches_the_full_review(self):
        build(self.profile, [self.a, self.b], quiet)
        unlabelled = self.pair("new", 2)
        mask_path(unlabelled).unlink()
        self.mask[0, :9] = 7  # labels under zero alpha carry over
        self.pair("a")
        rejected = np.zeros(self.mask.shape, bool)
        rejected[20:24, 20:30] = True
        for source in (self.a, unlabelled):
            with patch("model.detect", return_value=rejected):
                full = review(self.profile, source, quiet)
                fast = review(
                    self.profile, source, quiet, pair=read_pair(source), proposal_only=True
                )
            self.assertTrue(full.proposal.any())
            self.assertFalse(full.proposal[rejected].any())
            for name in ("proposal", "unfiltered", "old", "rgba"):
                np.testing.assert_array_equal(getattr(fast, name), getattr(full, name))
            self.assertEqual(fast.held_out, full.held_out)
            self.assertIsNone(fast.color_checks)
            visible = full.rgba[:, :, 3] > 0
            self.assertEqual(full.tiles, review_tiles(full.old, full.proposal, visible))
            self.assertEqual(
                full.filtered_tiles, review_tiles(full.unfiltered, full.proposal, visible)
            )
            self.assertEqual(full.baseline, compare(full.old, full.unfiltered, visible))
            self.assertEqual(full.errors, edge_errors(full.old, full.proposal, full.rgba[:, :, 3]))
            self.assertEqual(full.tint_tiles, tint_tiles(full.rgba, full.old, full.proposal))
            self.assertEqual(
                full.color_checks, colors.rank(full.rgba, full.old, full.proposal)
            )

    def test_duplicate_holdout_and_unseen_sheet(self):
        alias = self.pair("alias")
        records = build(self.profile, [self.a, alias, self.b], quiet)
        self.assertEqual(len(records), 2)
        result = review(self.profile, alias, quiet)
        self.assertTrue(result.held_out)
        self.assertGreater(result.metrics["soft_iou"], 0.95)
        source = self.pair("new", 2)
        mask_path(source).unlink()
        new = review(self.profile, source, quiet)
        self.assertIsNone(new.metrics)
        self.assertFalse(new.held_out)
        self.assertFalse(new.proposal[:5].any())
        folder = stage(new, work=self.root)
        self.assertTrue((folder / "prediction.png").exists())
        self.assertFalse(mask_path(source).exists())
        approve(new, new.proposal, self.root)
        np.testing.assert_array_equal(read_pair(source)[1], new.proposal)

    def test_no_self_scoring_or_conflicting_labels(self):
        build(self.profile, [self.a], quiet)
        with self.assertRaisesRegex(ValueError, "only training"):
            review(self.profile, self.a, quiet)
        alias = self.pair("alias")
        Image.fromarray(255 - self.mask).save(mask_path(alias))
        with self.assertRaisesRegex(ValueError, "conflicting masks"):
            build(self.profile, [self.a, alias], quiet)

    def test_reviewed_blank_requires_matching_artwork_and_a_saved_mask(self):
        empty = np.zeros_like(self.mask)
        Image.fromarray(empty).save(mask_path(self.a))
        key = fingerprint(self.rgba)
        with patch("model.REVIEWED_EMPTY", {key}):
            np.testing.assert_array_equal(read_pair(self.a)[1], empty)
            records = build(self.profile, [self.a, self.b], quiet)
            self.assertIn(key, records)
            with np.load(self.profile) as profile:
                self.assertFalse(profile[key][:, -1].any())
            changed = self.rgba.copy()
            changed[10, 10, 0] += 1
            Image.fromarray(changed).save(self.a)
            self.assertIsNone(read_pair(self.a)[1])
            Image.fromarray(self.rgba).save(self.a)
            mask_path(self.a).unlink()
            self.assertIsNone(read_pair(self.a)[1])

    def test_red_channel_templates_and_size(self):
        rgba = np.zeros_like(self.rgba)
        rgba[:, :, 0] = self.mask
        Image.fromarray(rgba).save(mask_path(self.a))
        np.testing.assert_array_equal(read_pair(self.a)[1], self.mask)
        Image.fromarray(np.zeros_like(self.mask)).save(mask_path(self.a))
        self.assertIsNone(read_pair(self.a)[1])
        Image.new("L", (2, 3)).save(mask_path(self.a))
        with self.assertRaisesRegex(ValueError, "Size mismatch"):
            read_pair(self.a)

    def test_approval_backs_up_and_rejects_stale_result(self):
        build(self.profile, [self.a], quiet)
        before = mask_path(self.b).read_bytes()
        result = review(self.profile, self.b, quiet)
        self.assertEqual(mask_path(self.b).read_bytes(), before)
        draft = result.old.copy()
        draft[20, 24] = 73
        folder = approve(result, draft, self.root)
        self.assertEqual((folder / "before.png").read_bytes(), before)
        np.testing.assert_array_equal(read_pair(self.b)[1], draft)
        with self.assertRaisesRegex(ValueError, "changed"):
            approve(result, result.proposal, self.root)

    def test_soft_metrics_and_disagreement_ranking(self):
        old = np.zeros((10, 267), np.uint8)
        new = old.copy()
        old[0, [0, 1, 130]] = [255, 40, 255]
        new[0, [1, 130, 260]] = [80, 0, 255]
        visible = np.ones_like(old, bool)
        visible[0, 0] = False
        self.assertEqual(
            compare(old, new, visible), {"added": 1, "removed": 1, "soft_iou": 40 / 590}
        )
        self.assertEqual(review_tiles(old, new, visible), [(128, 0), (256, 0), (0, 0)])
        self.assertEqual(review_tiles(None, new, visible)[0], (0, 0))

    def test_tile_ranking_sums_partial_tiles_and_keeps_tie_order(self):
        scores = np.full((TILE + 2, 2 * TILE + 3), 255, np.uint8)
        # Full tiles exceed 16 bits. Equal tiles stay in reading order.
        self.assertEqual(
            _rank_tiles(scores), [(0, 0), (128, 0), (256, 0), (0, 128), (128, 128), (256, 128)]
        )
        scores[:] = 0
        scores[0, 256] = scores[129, 0] = scores[129, 130] = 9
        scores[5, 5] = 10
        self.assertEqual(_rank_tiles(scores), [(0, 0), (256, 0), (0, 128), (128, 128)])
        self.assertEqual(_rank_tiles(np.ones((1, 1), np.uint8)), [(0, 0)])
        for shape in ((0, 0), (0, 5), (5, 0), (3, 3)):
            self.assertEqual(_rank_tiles(np.zeros(shape, np.uint8)), [])

    def test_tint_ranking_matches_whole_sheet_scores(self):
        rng = np.random.default_rng(7)
        shape = 2 * TILE + 5, 3 * TILE + 1
        rgba = rng.integers(0, 256, (*shape, 4), np.uint8)
        old = rng.integers(0, 256, shape, np.uint8)
        for density in (0.0005, 0.1, 0.5, 0.9, 1):
            with self.subTest(density=density):
                pred = np.where(rng.random(shape) < density, 255 - old, old)
                delta = np.maximum(old, pred) - np.minimum(old, pred)
                impact = np.abs(tint_delta(rgba)).max(axis=2)
                sums = {}
                for (y, x), score in np.ndenumerate(np.rint(delta * impact / 255)):
                    tile = x // TILE * TILE, y // TILE * TILE
                    sums[tile] = sums.get(tile, 0) + int(score)
                order = sorted(sums, key=lambda t: (-sums[t], t[1], t[0]))
                self.assertEqual(tint_tiles(rgba, old, pred), [t for t in order if sums[t]])

    def test_tint_ranking_rounds_each_pixel_before_summing(self):
        rgba = np.full((4, 2 * TILE, 4), [255, 0, 0, 127], np.uint8)
        rgba[:, TILE:, 3] = 128
        old = np.zeros(rgba.shape[:2], np.uint8)
        # Pure red changes by its alpha, so one mask step scores just under or over a half.
        for step in (1, 16):
            with self.subTest(step=step):
                pred = old.copy()
                pred[:, ::step] = 1
                self.assertEqual(tint_tiles(rgba, old, pred), [(TILE, 0)])

    def test_tint_ranking_uses_color_and_source_alpha(self):
        rgba = np.full((130, 260, 4), [255, 0, 0, 255], np.uint8)
        old = np.zeros(rgba.shape[:2], np.uint8)
        pred = old.copy()
        pred[0, 0] = pred[0, 128] = pred[0, 256] = pred[129, 0] = 255
        rgba[0, 0, :3] = 0
        rgba[0, 128, 3] = 60
        rgba[0, 256, 3] = 0
        self.assertEqual(tint_tiles(rgba, old, pred), [(0, 128), (128, 0)])
        self.assertIsNone(tint_tiles(rgba, None, pred))
        self.assertEqual(tint_tiles(rgba, old, old), [])
        np.testing.assert_allclose(tint_delta(rgba)[0, 128], [-60, 60, 60])
        # Gray is unchanged. The saturation boost clips on vivid reds.
        rgba[0, 1] = [70, 70, 70, 255]
        rgba[0, 2] = [100, 75, 80, 255]
        np.testing.assert_allclose(tint_delta(rgba)[0, 1:3], [[0, 0, 0], [-45, 25, 20]])

    def test_sprite_separation_and_warm_guard(self):
        pixels = np.zeros_like(self.rgba)
        pixels[:36, :36] = [50, 50, 50, 240]
        pixels[3:33, 3:33] = 0
        pixels[10:22, 10:22] = [200, 155, 155, 255]  # flat, washed-out fabric
        pixels[14:30, 40:56] = [125, 50, 85, 255]  # dark fabric
        pixels[40, 60] = [1, 2, 3, 1]  # detached fragment
        regions = segment(pixels)
        rejected = regions.rejected(np.zeros(3))
        np.testing.assert_array_equal(rejected, sprite_at(pixels, 0, 0))
        self.assertFalse(rejected[40, 60])
        self.assertFalse(rejected[14, 14])
        self.assertFalse(rejected[15, 45])
        self.assertIsNone(sprite_at(pixels, -1, 0))
        self.assertIsNone(sprite_at(pixels, 5, 5))
        self.assertFalse(regions.rejected(np.ones(3)).any())
        self.assertEqual(segment(pixels * 0).examples(self.mask).shape, (0, 49))

    def test_held_out_region_detector_and_pixel_only_mode(self):
        sources = []
        for n in range(2):
            rgba = np.zeros((100, 200, 4), np.uint8)
            mask = np.zeros(rgba.shape[:2], np.uint8)
            for i in range(50):
                x, y = (i % 10) * 20, (i // 10) * 20
                is_cloak = i % 2
                rgba[y : y + 14, x : x + 14] = (
                    [130 + n, 30, 50, 255] if is_cloak else [100 + n, 100, 100, 255]
                )
                if is_cloak:
                    mask[y : y + 14, x : x + 14] = 255
            path = self.root / f"train{n}-original.png"
            Image.fromarray(rgba).save(path)
            Image.fromarray(mask).save(mask_path(path))
            sources.append(path)
        examples = segment(rgba).examples(mask)
        self.assertIsNone(detect([examples[:3]], rgba))
        opaque = rgba.copy()
        opaque[:, :, 3] = 255
        self.assertIsNone(detect([examples], opaque))
        rejected = detect([examples], rgba)
        self.assertTrue(rejected[1, 1])
        self.assertFalse(rejected[1, 21])
        build(self.profile, sources, quiet)
        filtered = review(self.profile, sources[0], quiet)
        plain = review(self.profile, sources[0], quiet, filter_regions=False)
        np.testing.assert_array_equal(filtered.unfiltered, plain.proposal)
        self.assertIsNone(plain.unfiltered)
        self.assertEqual(plain.metrics, filtered.baseline)
        folder = stage(filtered, work=self.root)
        self.assertTrue((folder / "comparison.png").exists())
        self.assertTrue((folder / "unfiltered.png").exists())

    def test_context_matches_at_block_edges(self):
        rgba = np.random.default_rng(42).integers(256, size=(80, 620, 4), dtype=np.uint8)
        y = np.array([2, 47, 78])
        x = np.array([512, 513, 550])
        np.testing.assert_array_equal(features(rgba, y, x), features(rgba[:, 488:], y, x - 488))


if __name__ == "__main__":
    unittest.main()

"""Soft coverage on mixed effects and training stability after mask edits."""

import unittest

import edges
import numpy as np
from sampling import choose


class RefinementTests(unittest.TestCase):
    def test_feather_keeps_soft_ink_and_respects_a_separate_warm_prop(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        mask[15:35, 5:25] = 255
        art[20, 12:15] = [12, 8, 8, 255]
        mask[20, 12:15] = [90, 0, 255]
        art[35:42, 34:41] = [114, 85, 69, 255]
        art[38, 37] = [12, 8, 8, 255]
        mask[38, 37] = 90

        default = mask.copy()
        edges.refine_boundaries(art, island, default)
        edges.refine_boundaries(art, island, mask, ink_style="feather")
        self.assertEqual(default[20, 12], 84)
        np.testing.assert_array_equal(mask[20, 12:15], [94, 0, 255])
        self.assertEqual(mask[38, 37], default[38, 37])
        self.assertLess(mask[38, 37], 90)

    def test_feather_tapers_only_the_weakly_supported_side_of_a_line(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        mask[15:35, 5:25] = 255
        art[20, 25:27] = [18, 12, 13, 255]
        mask[20, 25:27] = 76
        default = mask.copy()
        edges.refine_boundaries(art, island, default)
        edges.refine_boundaries(art, island, mask, ink_style="feather")
        np.testing.assert_array_equal(default[20, 25:27], [80, 80])
        np.testing.assert_array_equal(mask[20, 25:27], [80, 72])

    def test_dark_warm_seam_inside_red_fabric_stays_clear(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        mask[15:35, 5:25] = 255
        art[17:32, 15] = [32, 20, 19, 255]
        mask[17:32, 15] = 0
        edges.refine_boundaries(art, island, mask)
        self.assertFalse(mask[17:32, 15].any())

    def test_reviewed_preserve_follows_cloth_and_tapers_detached_fringe(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        mask[15:35, 5:25] = 255
        art[18, 12] = [4, 4, 4, 255]
        art[22, 12] = [206, 187, 191, 255]
        art[35, 41] = [115, 66, 74, 90]
        mask[18, 12] = mask[22, 12] = mask[35, 41] = 40
        edges.refine_boundaries(art, island, mask, ink_style="preserve")
        self.assertGreater(mask[18, 12], 40)
        self.assertGreater(mask[22, 12], 40)
        self.assertTrue(0 < mask[35, 41] < 40)

    def test_supported_red_interior_stops_at_needle_and_other_islands(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        art[15:35, 19] = [198, 198, 198, 255]
        art[19, 15, 3] = 0
        art[20, 15, 3] = 170
        island[21, 15] = False
        mask[21, 15] = 37
        edges.refine_boundaries(art, island, mask)
        self.assertEqual(mask[22, 15], 255)
        self.assertEqual(mask[19, 15], 0)
        self.assertTrue(0 < mask[20, 15] < 255)
        self.assertEqual(mask[21, 15], 37)
        self.assertFalse(mask[:, 19:].any())
        mask.fill(0)
        edges.refine_boundaries(art, island, mask)
        self.assertFalse(mask.any())

    def test_violet_tendril_and_warm_prop_do_not_seed_cloth(self):
        art, island, mask = self.bright_pose()
        art[15:35, 5:25] = [121, 64, 75, 255]
        art[15:35, 30:40] = [110, 70, 110, 255]
        art[36:] = [155, 145, 118, 255]
        mask[15:35, 5:13] = 230
        mask[18, 35] = mask[40, 20] = 76
        edges.refine_boundaries(art, island, mask)
        self.assertEqual(mask[18, 35], 0)
        self.assertEqual(mask[40, 20], 0)
        self.assertEqual(mask[20, 12], 255)

    def test_motion_lift_tapers_without_painting_empty_trails(self):
        art = np.full((40, 40, 4), [160, 86, 99, 160], np.uint8)
        art[:10] = 255
        art[-5:] = [48, 25, 29, 100]
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[12:30, 5:25] = 150
        mask[19, 15] = 0
        art[20, 15, 3] = 45
        edges.refine_boundaries(art, np.ones_like(mask, bool), mask)
        self.assertEqual(mask[19, 15], 0)
        self.assertTrue(150 < mask[20, 15] < mask[21, 15])
        self.assertFalse(mask[:, 25:].any())

    def bright_pose(self):
        art = np.full((48, 48, 4), [5, 5, 5, 255], np.uint8)
        art[:12] = 255
        art[15:35, 5:25] = [179, 95, 112, 255]
        art[19:31, 10:21] = [249, 125, 149, 255]
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[15:35, 5:10] = 230
        return art, np.ones_like(mask, bool), mask

    def test_pink_interior_needs_support_on_its_side_of_the_needle(self):
        art, island, mask = self.bright_pose()
        art[15:35, 19] = [214, 189, 189, 255]
        art[20, 12] = [233, 112, 218, 255]
        art[21, 12, 3] = 80
        art[22, 12, 3] = 195
        island[23, 12] = False
        edges.recover_pink_folds(art, island, mask)
        self.assertEqual(mask[19, 12], 255)
        self.assertFalse(mask[20, 12])
        self.assertFalse(mask[21, 12])
        self.assertTrue(0 < mask[22, 12] < 255)
        self.assertFalse(mask[23, 12])
        self.assertFalse(mask[:, 19:].any())
        self.assertFalse(mask[:15].any())

    def test_shaded_pink_needs_its_own_votes(self):
        art, island, mask = self.bright_pose()
        art[18:28, 30:40] = [118, 45, 86, 255]
        mask[18:20, 30:40] = 100
        art[32:42, 30:40] = [118, 45, 86, 255]
        mask[32, 31] = 210
        edges.recover_pink_folds(art, island, mask)
        self.assertEqual(mask[24, 35], 255)
        self.assertEqual(mask[32, 31], 210)
        self.assertFalse(mask[33:42, 30:40].any())

    def test_pink_fill_skips_blur_flashes_and_unsupported_effects(self):
        for variant in ("no ink", "no white", "no prediction", "blur", "violet"):
            art, island, mask = self.bright_pose()
            if variant == "no ink":
                art[art[:, :, 0] == 5] = [100, 80, 80, 255]
            elif variant == "no white":
                art[:12] = [20, 20, 20, 255]
            elif variant == "no prediction":
                mask.fill(0)
            elif variant == "blur":
                art[25:, :, 3] = 90
            else:
                art[15:35, 5:10] = [202, 72, 195, 255]
            before = mask.copy()
            edges.recover_pink_folds(art, island, mask)
            np.testing.assert_array_equal(mask, before, err_msg=variant)

    def test_well_covered_flash_keeps_color_at_edges_and_removes_it_from_metal(self):
        art = np.full((50, 60, 4), [143, 85, 85, 255], np.uint8)
        art[:10] = 255
        mask = np.full(art.shape[:2], 255, np.uint8)
        mask[:10] = 0
        art[20, 20:25] = [
            [225, 206, 206, 255],
            [191, 150, 150, 255],
            [191, 150, 150, 255],
            [225, 206, 206, 40],
            [214, 189, 189, 255],
        ]
        mask[20, 20:25] = [92, 140, 0, 76, 144]
        self.assertEqual(edges.route_effects(art, mask, None), (0, 1))
        self.assertEqual(mask[20, 20], 0)
        self.assertTrue(140 < mask[20, 21] <= 204)
        self.assertEqual(mask[20, 22], 0)
        self.assertEqual(mask[20, 23], 76)
        self.assertTrue(0 < mask[20, 24] < 144)
        self.assertTrue((mask[21:] == 255).all())

    def test_intense_flash_preserves_existing_metal_and_cloth_prediction(self):
        art = np.full((50, 60, 4), [211, 182, 182, 255], np.uint8)
        art[:10] = 255
        art[15:20] = [227, 206, 206, 255]
        mask = np.full(art.shape[:2], 255, np.uint8)
        mask[:10] = 0
        mask[15:20] = 132
        before = mask.copy()
        self.assertEqual(edges.route_effects(art, mask, None), (0, 0))
        np.testing.assert_array_equal(mask, before)

    def test_well_supported_rim_does_not_gain_color_from_one_weak_pixel(self):
        art = np.full((50, 60, 4), [143, 85, 85, 255], np.uint8)
        art[:10] = 255
        art[15:20] = [191, 150, 150, 255]
        art[16, 20] = [225, 206, 206, 255]
        mask = np.full(art.shape[:2], 255, np.uint8)
        mask[:10] = 0
        mask[16, 20:22] = [92, 140]
        self.assertEqual(edges.route_effects(art, mask, None), (0, 1))
        self.assertEqual(mask[16, 20], 0)
        self.assertEqual(mask[16, 21], 140)

    def test_gray_flash_limits_patchy_fill_and_keeps_soft_edges(self):
        art = np.full((50, 60, 4), [87, 87, 87, 255], np.uint8)
        art[:12] = 255
        art[20:40] = [166, 128, 136, 255]
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[20:40] = 150
        mask[24:30] = 255
        mask[39] = 60
        self.assertEqual(edges.route_effects(art, mask, None), (0, 1))
        self.assertTrue((mask[20:39] == 150).all())
        self.assertTrue((mask[39] == 60).all())
        self.assertFalse(mask[:20].any())
        self.assertEqual(edges.route_effects(art, mask, None), (0, 0))

    def test_gray_flash_requires_uniform_diluted_pigment(self):
        for variant in ("strong", "mixed", "ink", "faded"):
            art = np.full((50, 60, 4), [85, 85, 85, 255], np.uint8)
            art[:12] = 255
            art[20:40] = [166, 128, 136, 255]
            mask = np.zeros(art.shape[:2], np.uint8)
            mask[20:40] = 255
            if variant == "mixed":
                art[22:28] = [120, 60, 72, 255]
                mask[20:34] = 140
            elif variant == "ink":
                art[:6] = [8, 8, 8, 255]
                mask[20:34] = 140
            elif variant == "faded":
                art[20:40] = [190, 162, 168, 255]
            before = mask.copy()
            changes = edges.route_effects(art, mask, None)
            if variant == "faded":
                self.assertEqual(changes, (0, 1))
                self.assertTrue((mask[20:40] == 128).all())
            else:
                self.assertEqual(changes, (0, 0))
                np.testing.assert_array_equal(mask, before)

    def fold(self):
        art = np.full((10, 15, 4), [6, 6, 6, 255], np.uint8)
        mask = np.zeros(art.shape[:2], np.uint8)
        art[2:8, 2:5] = [111, 55, 66, 255]
        mask[2:8, 2:5] = 255
        return art, np.ones_like(mask, bool), mask

    def outlined_pose(self):
        art = np.full((48, 64, 4), [3, 3, 3, 255], np.uint8)
        art[:10] = 255
        art[16:40, 10:42] = [120, 60, 70, 255]
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[16:40, 10:42] = 255
        return art, np.ones_like(mask, bool), mask

    def test_ink_cleanup_preserves_strong_votes_padding_and_other_islands(self):
        art, island, mask = self.outlined_pose()
        art[16, 15:20] = [5, 3, 3, 255]
        art[16, 16] = [7, 7, 9, 255]
        island[16, 18] = False
        art[16, 19, 3] = 0
        mask[16, 15:20] = [14, 16, 80, 14, 14]
        edges.refine_folds(art, island, mask)
        np.testing.assert_array_equal(mask[16, 15:20], [0, 0, 80, 14, 14])

    def test_ink_lift_requires_local_cloth_and_measurable_pigment(self):
        art, island, mask = self.outlined_pose()
        art[16, 15:19] = art[43, 22] = [8, 4, 5, 255]
        art[16, 16, 3] = 50
        art[16, 17] = [8, 0, 0, 255]
        mask[16, 15:19] = [40, 40, 40, 0]
        mask[43, 22] = 40
        edges.refine_folds(art, island, mask)
        self.assertTrue(40 < mask[16, 15] <= 72)
        np.testing.assert_array_equal(mask[16, 16:19], [40, 40, 0])
        self.assertEqual(mask[43, 22], 40)

    def test_reviewed_ink_separates_internal_folds_from_bare_outlines(self):
        for style, expected in [(None, [0, 59]), ("preserve", [14, 59]), ("outline", [0, 40])]:
            art, island, mask = self.outlined_pose()
            art[16, 15:17] = [[5, 3, 3, 255], [8, 4, 5, 255]]
            mask[16, 15:17] = [14, 40]
            edges.refine_folds(art, island, mask, ink_style=style)
            np.testing.assert_array_equal(mask[16, 15:17], expected)

    def test_contact_recovers_textured_cloth_only_on_the_red_side(self):
        for variant in ("contact", "flat", "no prop", "no highlight", "warm gray", "tiny core"):
            art, island, mask = self.outlined_pose()
            if variant != "flat":
                art[16:40, 10:42, 0] = np.tile([85, 105, 125, 145], 8)
            if variant != "no prop":
                art[10:, 42:] = [87, 71, 52, 255]
            if variant == "no highlight":
                art[:10, :, :3] = 2
            if variant == "warm gray":
                art[10:, 42:] = [120, 114, 109, 255]
            if variant == "tiny core":
                art = np.pad(art, ((0, 192), (0, 128), (0, 0)), mode="edge")
                art[48:] = [87, 71, 52, 255]
                art[:16] = 255
                art[48:72] = [3, 3, 3, 255]
                mask = np.pad(mask, ((0, 192), (0, 128)))
                island = np.ones_like(mask, bool)
            art[26, 41:43] = [[10, 5, 6, 255], [24, 15, 13, 255]]
            art[28, 41] = [9, 4, 4, 255]
            mask[26, 41:43] = 110
            mask[28, 41] = 110
            edges.refine_folds(art, island, mask)
            if variant == "contact":
                self.assertTrue(110 < mask[26, 41] <= 158)
            else:
                self.assertEqual(mask[26, 41], 110, variant)
            self.assertEqual(mask[26, 42], 110)
            if variant in ("warm gray", "tiny core"):
                self.assertGreater(mask[28, 41], 110)

    def blurred_fold(self):
        art = np.full((48, 72, 4), [3, 3, 3, 255], np.uint8)
        art[6:42, 4:45] = [120, 60, 70, 255]
        art[6:42, 4:45, 0] = np.arange(90, 131)
        art[6:42, 45:60] = [220, 121, 140, 255]
        art[:12, :, 3] = 150
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[6:42, 4:60] = 255
        return art, np.ones_like(mask, bool), mask

    def test_blurred_pink_requires_support_and_preserves_glare_and_effects(self):
        art, island, mask = self.blurred_fold()
        art[12, 50:53] = [[220, 207, 210, 255], [220, 121, 215, 255], [220, 121, 140, 64]]
        mask[12, 49:55] = [151, 150, 150, 150, 150, 0]
        island[12, 53] = False
        mask[25:30, 47:52] = 0
        mask[27, 49] = 151
        edges.refine_folds(art, island, mask)
        self.assertTrue(151 < mask[12, 49] <= 215)
        np.testing.assert_array_equal(mask[12, 50:55], [150, 150, 150, 150, 0])
        self.assertEqual(mask[27, 49], 151)

    def test_blurred_shadow_tapers_with_opacity_and_respects_ink_and_props(self):
        art, island, mask = self.blurred_fold()
        art[20, 20:26] = [
            [32, 20, 24, 255],
            [40, 25, 33, 255],
            [47, 35, 31, 255],
            [32, 20, 24, 128],
            [10, 10, 10, 255],
            [32, 20, 24, 255],
        ]
        mask[20, 20:26] = [110, 110, 110, 110, 180, 0]
        edges.refine_folds(art, island, mask)
        self.assertTrue(110 < mask[20, 23] < mask[20, 20] <= 206)
        self.assertGreater(mask[20, 21], 110)
        np.testing.assert_array_equal(mask[20, [22, 24, 25]], [110, 180, 0])

    def test_blur_skips_flat_fills_opaque_props_and_washed_out_ink(self):
        for variant in ("flat", "opaque", "no ink"):
            art, island, mask = self.blurred_fold()
            if variant == "flat":
                art[6:42, 4:45, 0] = 120
            elif variant == "opaque":
                art[:, :, 3] = 255
            else:
                art[mask == 0] = 255
            mask[12, 49] = 151
            art[20, 20] = [32, 20, 24, 255]
            mask[20, 20] = 110
            before = mask.copy()
            edges.refine_folds(art, island, mask)
            np.testing.assert_array_equal(mask, before, err_msg=variant)

    def test_blur_strength_fades_as_opaque_ink_dominates_the_sprite(self):
        weights = []
        for width in (0, 160, 256):
            art, _, mask = self.blurred_fold()
            ink = np.full((len(art), width, 4), [3, 3, 3, 255], np.uint8)
            ink[:6, :, 3] = 150
            art = np.hstack([art, ink])
            mask = np.pad(mask, ((0, 0), (0, width)))
            mask[12, 49] = 151
            edges.refine_folds(art, np.ones_like(mask, bool), mask)
            weights.append(mask[12, 49])
        full, partial, protected = weights
        self.assertTrue(full > partial > protected)
        self.assertEqual(protected, 151)

    def test_fold_requires_local_cloth_and_partial_confidence(self):
        art, island, mask = self.fold()
        art[2:8, 5] = art[4, 12] = [24, 12, 15, 255]
        mask[2:8, 5] = [150, 120, 0, 190, 220, 145]
        mask[4, 12] = 145
        art[5, 5, 3] = 64
        island[7, 5] = False
        edges.refine_folds(art, island, mask)
        np.testing.assert_array_equal(mask[2:8, 5], [214, 120, 0, 190, 255, 145])
        self.assertEqual(mask[4, 12], 145)

    def test_fold_cannot_borrow_evidence_from_padding_or_another_sprite(self):
        art, island, mask = self.fold()
        art[3, 12] = art[4, 12] = art[2, 2]
        mask[3:5, 12] = 255
        island[3, 12] = False
        art[4, 12, 3] = 0
        art[4, 11] = [32, 17, 19, 255]
        mask[4, 11] = 160
        before = mask.copy()
        edges.refine_folds(art, island, mask)
        np.testing.assert_array_equal(mask, before)

    def test_warm_boundary_needs_brown_neighbors_on_this_island(self):
        art, island, mask = self.fold()
        art[3:6, 9] = [90, 72, 57, 255]
        art[4, 8] = art[4, 5] = art[4, 10] = [66, 49, 49, 255]
        mask[4, 8] = mask[4, 5] = 90
        mask[4, 10] = 255
        island[3, 9] = False
        edges.refine_folds(art, island, mask)
        self.assertEqual(mask[4, 8], 90)
        island[3, 9] = True
        edges.refine_folds(art, island, mask)
        self.assertTrue(0 < mask[4, 8] < 90)
        self.assertEqual(mask[4, 5], 90)
        self.assertEqual(mask[4, 10], 255)

    def test_neutral_highlights_keep_faint_pigment_on_washed_out_cloth(self):
        art, island, mask = self.fold()
        art[art[:, :, 0] == 6] = [185, 185, 185, 255]
        art[4, 5:10] = [
            [175, 170, 170, 100],
            [110, 106, 106, 255],
            [170, 170, 170, 220],
            [140, 132, 140, 57],
            [140, 132, 140, 8],
        ]
        mask[4, 5:10] = [6, 26, 50, 51, 60]
        edges.refine_folds(art, island, mask)
        np.testing.assert_array_equal(mask[4, 5:10], [6, 26, 0, 24, 60])

    def test_neutral_cleanup_protects_ink_and_requires_cloth_evidence(self):
        art, island, mask = self.fold()
        art[4, 5:8] = [[99, 90, 99, 217], [6, 6, 6, 255], [80, 80, 80, 255]]
        mask[4, 5:8] = [15, 45, 190]
        island[:, :5] = False
        edges.refine_folds(art, island, mask)
        self.assertEqual(mask[4, 5], 15)
        island[:, :5] = True
        edges.refine_folds(art, island, mask)
        np.testing.assert_array_equal(mask[4, 5:8], [0, 45, 190])

    def trail(self):
        art = np.full((60, 100, 4), [250, 250, 250, 150], np.uint8)
        art[:5] = [48, 48, 48, 100]
        art[10:40, 20:40] = [208, 165, 173, 220]
        mask = np.zeros(art.shape[:2], np.uint8)
        mask[10:40, 20:40] = 165
        return art, mask

    def test_pale_pink_channel_tie_needs_local_support_and_preserves_white(self):
        results = []
        for variant in ("isolated", "supported", "faint"):
            art, mask = self.trail()
            art[18:23, 28:33] = [210, 188, 188, 255]
            if variant == "isolated":
                mask[18:23, 28:33] = 0
            if variant == "faint":
                art[20, 30, 3] = 36
            mask[20, 30] = 40
            art[15, 30] = [248, 248, 248, 255]
            mask[15, 30] = 0
            edges.refine_overlay(art, np.ones_like(mask, bool), mask)
            self.assertEqual(mask[15, 30], 0)
            results.append(int(mask[20, 30]))
        isolated, supported, faint = results
        self.assertTrue(0 < supported - isolated <= 48)
        self.assertEqual(faint, 40)

    def test_trail_only_restores_supported_pink_on_this_island(self):
        art, mask = self.trail()
        art[20, 40:44] = [215, 200, 203, 185]
        art[20, 45] = [230, 170, 220, 200]
        art[20, 46] = [215, 200, 203, 10]
        art[20, 80] = art[20, 40]
        mask[20, 41] = 240
        island = np.ones(mask.shape, bool)
        island[20, 43] = False
        edges.refine_overlay(art, island, mask)
        self.assertEqual(mask[15, 25], 255)
        self.assertTrue(0 < mask[20, 40] < 255)
        self.assertEqual(mask[20, 41], 240)
        self.assertFalse(mask[20, 43:].any())
        self.assertFalse(mask[:10].any())

    def test_trail_protects_empty_predictions_crisp_ink_and_dark_cloth(self):
        for variant in ("empty", "ink", "dark", "no dark material", "web"):
            art, mask = self.trail()
            if variant == "empty":
                mask.fill(0)
            elif variant == "ink":
                art[:5] = [3, 3, 3, 255]
            elif variant == "dark":
                art[40:55] = [115, 58, 69, 255]
                mask[40:55] = 255
            elif variant == "no dark material":
                art[:5] = [225, 225, 225, 200]
            else:
                art = np.tile(art, (4, 4, 1))
                mask = np.pad(mask, ((0, 180), (0, 300)))
            before = mask.copy()
            edges.refine_overlay(art, np.ones(mask.shape, bool), mask)
            np.testing.assert_array_equal(mask, before, err_msg=variant)

    def test_violet_overlay_needs_a_real_mixed_boundary(self):
        art = np.full((50, 70, 4), [115, 55, 67, 255], np.uint8)
        art[:, :15] = [201, 138, 198, 255]
        mask = np.full(art.shape[:2], 180, np.uint8)
        island = np.ones_like(mask, bool)
        edges.refine_overlay(art, island, mask)
        self.assertTrue((mask == 180).all())
        art[:, 15:18] = [150, 90, 114, 255]
        art[:, 18:20] = [150, 90, 132, 255]
        art[:, 48:] = art[:, 18:19]
        mask[10, 15] = 0
        island[20, 16] = False
        edges.refine_overlay(art, island, mask)
        self.assertEqual(mask[12, 10], 0)
        self.assertGreater(mask[12, 15], 180)
        self.assertTrue(0 < mask[12, 18] < 180)
        self.assertEqual(mask[10, 15], 0)
        self.assertEqual(mask[20, 16], 180)
        self.assertTrue((mask[:, 48:] == 180).all())

    def test_tendril_rim_separates_violet_spill_from_supported_red(self):
        art = np.full((50, 70, 4), [115, 55, 67, 255], np.uint8)
        art[:, :15] = [201, 138, 198, 255]
        art[:, 15:18] = [150, 90, 114, 255]
        mask = np.full(art.shape[:2], 255, np.uint8)
        mask[:, :18] = 160
        island = np.ones_like(mask, bool)
        art[20, 10:14] = [[24, 16, 24, 255], [12, 4, 12, 255], [24, 16, 24, 24], [24, 16, 24, 255]]
        art[20, 18:21] = [120, 66, 74, 255]
        island[20, 13] = False
        mask[20, 18:21] = [90, 0, 225]
        mask[20, 60] = 90
        edges.refine_overlay(art, island, mask)
        np.testing.assert_array_equal(mask[20, 10:14], [0, 160, 160, 160])
        self.assertTrue(90 < mask[20, 18] <= 186)
        self.assertEqual(mask[20, 19], 0)
        self.assertEqual(mask[20, 20], 255)
        self.assertEqual(mask[20, 60], 90)

    def test_edit_only_replaces_the_removed_sample(self):
        group = np.ones((120, 80), bool)
        picks = choose(group, 150, 42)
        self.assertEqual(len(np.unique(picks)), 150)
        np.testing.assert_array_equal(picks, choose(group, 150, 42))
        self.assertFalse(np.array_equal(picks, choose(group, 150, 43)))
        group.flat[picks[0]] = False
        changed = choose(group, 150, 42)
        self.assertEqual(len(set(picks) & set(changed)), 149)
        self.assertNotIn(picks[0], changed)
        group[:] = False
        self.assertFalse(choose(group, 10, 42).size)
        group[0, 1] = True
        np.testing.assert_array_equal(choose(group, 10, 42), [1])

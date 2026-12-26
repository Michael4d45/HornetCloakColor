import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import model
import neural
import numpy as np
from PIL import Image


@unittest.skipUnless(neural.AVAILABLE, "PyTorch is not installed")
class NeuralTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _make_sheet(self, name: str, shift: int):
        rgba = np.zeros((96, 96, 4), np.uint8)
        mask = np.zeros((96, 96), np.uint8)
        # Red cloak patch + white slash overlay + neutral negative island
        rgba[16:56, 16 + shift : 56 + shift] = [140, 72, 76, 255]
        rgba[24:44, 24 + shift : 44 + shift] = [205, 168, 170, 255]
        mask[16:56, 16 + shift : 56 + shift] = 255
        rgba[64:84, 60:84] = [180, 180, 185, 255]
        src = self.root / f"{name}-original.png"
        Image.fromarray(rgba).save(src)
        Image.fromarray(mask).save(model.mask_path(src))
        return src, rgba, mask

    def test_features_zero_out_transparent_padding_and_compute_overlay(self):
        rgba = np.array(
            [[[120, 60, 64, 0], [120, 60, 64, 255], [200, 165, 167, 255]]], dtype=np.uint8
        )
        t_rgba = neural.torch.from_numpy(np.transpose(rgba, (2, 0, 1))[None])
        feats = neural.make_features_torch(t_rgba)[0].numpy()
        self.assertEqual(feats.shape, (8, 1, 3))
        np.testing.assert_allclose(feats[:, 0, 0], 0.0)
        self.assertAlmostEqual(float(feats[7, 0, 1]), 0.0, places=4)
        self.assertGreater(float(feats[7, 0, 2]), 0.35)

    def test_residual_unet_starts_at_exact_prior_identity(self):
        dev = neural.torch.device("cpu")
        net = neural.CloakUNet(neural.RESIDUAL_CHANNELS, base=8, residual=True).to(dev)
        net.eval()
        rgba = np.zeros((32, 32, 4), np.uint8)
        rgba[4:28, 4:28] = [160, 90, 95, 255]
        prior = np.zeros((32, 32), np.uint8)
        prior[8:24, 8:24] = 180
        pred, std = neural.predict_models(
            [net], rgba, prior=prior, dev=dev, tta=False, return_std=True
        )
        np.testing.assert_array_equal(pred, prior)
        np.testing.assert_allclose(std, 0.0, atol=1e-5)

    def _use_small_tiles(self):
        for name, value in (("TILE_SIZE", 64), ("TILE_STRIDE", 48)):
            patcher = patch.object(neural, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _strip(self, tiles):
        """One row of tiles at x = 0, 48, 96...: an empty sheet, art to paste, and an empty prior."""
        self._use_small_tiles()
        shape = (64, 64 + 48 * (tiles - 1), 4)
        art = np.random.default_rng(11).integers(40, 220, shape, dtype=np.uint8)
        art[:, :, 3] = 255
        return np.zeros_like(art), art, np.zeros(shape[:2], np.uint8)

    def _net(self, seed=3, residual=True):
        """An untrained network with visible corrections, so folds and flips disagree."""
        neural.torch.manual_seed(seed)
        channels = neural.RESIDUAL_CHANNELS if residual else neural.BASE_CHANNELS
        net = neural.CloakUNet(channels, base=8, residual=residual)
        neural.nn.init.normal_(net.head.weight, std=0.02)
        return net.eval()

    def _predict(self, models, rgba, prior, **kwargs):
        """Return the prediction and the size of each batch the first network received."""
        sizes = []
        hook = models[0].register_forward_hook(lambda _m, args, _out: sizes.append(len(args[0])))
        kwargs = {"dev": neural.torch.device("cpu"), "tta": False, **kwargs}
        try:
            return neural.predict_models(models, rgba, prior=prior, **kwargs), sizes
        finally:
            hook.remove()

    def test_votes_reduce_to_the_same_bytes_as_a_stack(self):
        rng = np.random.default_rng(5)
        for count in (1, 3, 4, 5, 20):
            stack = rng.random((count, 2, 64, 64), dtype=np.float32)
            stack[:, 1] = stack[:1, 1] + rng.normal(0, 1e-6, (count, 64, 64))  # near agreement
            self.assertIsNone(neural._vote_stats(list(stack.copy()), False)[1])
            mean, var = neural._vote_stats(list(stack.copy()), True)
            self.assertEqual(mean.tobytes(), stack.mean(axis=0).tobytes(), count)
            self.assertEqual(var.tobytes(), stack.var(axis=0).tobytes(), count)

    def test_tiles_with_only_rejected_sprites_do_not_run(self):
        rgba, art, prior = self._strip(7)
        net = self._net()
        rgba[10:40, 5:25] = art[10:40, 5:25]  # tile 0, rejected
        rgba[10:40, 325:345] = art[10:40, 325:345]  # tile 6, kept
        prior[20:30, 330:340] = 180
        # The two visible tiles share a CPU batch, which must keep its size and slots.
        mask, sizes = self._predict([net], rgba, prior)
        self.assertEqual(sizes, [2])
        self.assertFalse(mask[:, :288].any())
        self.assertTrue(mask[:, 288:].any())

        rgba[10:40, 70:90] = art[10:40, 70:90]  # tile 1, rejected
        mask, sizes = self._predict([net], rgba, prior)
        self.assertEqual(sizes, [1])  # tiles 0 and 1 are dropped together
        self.assertFalse(mask[:, :288].any())
        self.assertTrue(mask[:, 288:].any())

        mask, sizes = self._predict([net], rgba, np.zeros_like(prior))
        self.assertEqual(sizes, [])
        self.assertFalse(mask.any())

        # A standalone profile has no prior to reject anything.
        mask, sizes = self._predict([self._net(residual=False)], rgba, None)
        self.assertEqual(sizes, [2, 1])
        self.assertTrue(mask[10:40, 5:25].any())

    def test_cpu_keeps_tiles_in_their_original_pairs(self):
        rgba, art, prior = self._strip(4)
        for x in (5, 70, 118, 180):  # one sprite in each tile; the outer two are rejected
            rgba[10:40, x : x + 20] = art[10:40, x : x + 20]
        prior[20:30, 75:85] = prior[20:30, 123:133] = 180
        models = [self._net()]
        mask, sizes = self._predict(models, rgba, prior)
        self.assertEqual(sizes, [2, 2])  # one batch would move tiles 1 and 2 to other slots
        (full, _), _ = self._predict(models, rgba, prior, return_std=True)
        self.assertEqual(mask.tobytes(), full.tobytes())

    def test_skipped_tiles_do_not_change_live_pixels_in_an_overlap(self):
        rgba, art, prior = self._strip(7)
        # Rejected art everywhere, except one kept sprite where tiles 1 and 2 overlap (x 96-112).
        # They sit in different CPU pairs. The sprite is faint and barely kept, so any stricter
        # cut-off on opacity or the prior drops it.
        rgba[:] = art
        rgba[9:51, 97:111] = 0
        rgba[10:50, 98:110] = art[10:50, 98:110]
        rgba[10:50, 98:110, 3] = 90
        prior[20:40, 100:108] = 1
        models = [self._net(1), self._net(2)]
        for kwargs in ({}, {"tta": True}, {"conf_tau": None}):
            mask, sizes = self._predict(models, rgba, prior, **kwargs)
            # The spread needs every visible tile, so this is the reference without skipping.
            (full, _), all_sizes = self._predict(models, rgba, prior, return_std=True, **kwargs)
            self.assertEqual(2 * len(sizes), len(all_sizes))
            self.assertEqual(mask.tobytes(), full.tobytes())
            self.assertFalse(np.array_equal(mask, prior))

    def test_sprites_touching_at_a_corner_stay_one_island(self):
        rgba, art, prior = self._strip(3)
        rgba[10:30, 10:50] = art[10:30, 10:50]
        rgba[30:50, 50:150] = art[30:50, 50:150]
        prior[15:25, 15:35] = 180
        mask, sizes = self._predict([self._net()], rgba, prior)
        self.assertEqual(sizes, [2, 1])
        self.assertTrue(mask[30:50, 120:150].any())
        rgba[30:50, 50] = 0
        mask, sizes = self._predict([self._net()], rgba, prior)
        self.assertEqual(sizes, [2])
        self.assertFalse(mask[:, 50:].any())

    def test_requested_spread_covers_rejected_sprites(self):
        rgba, art, prior = self._strip(1)
        rgba[10:40, 5:25] = art[10:40, 5:25]
        (mask, std), sizes = self._predict(
            [self._net(1), self._net(2)], rgba, prior, return_std=True
        )
        self.assertEqual(sizes, [1])
        self.assertFalse(mask.any())
        self.assertTrue(std[10:40, 5:25].any())
        self.assertFalse(std[rgba[:, :, 3] == 0].any())

    @unittest.skipUnless(neural.AVAILABLE and neural.torch.cuda.is_available(), "Needs CUDA")
    def test_cuda_packs_live_tiles_into_batches_of_the_original_size(self):
        rgba, art, prior = self._strip(19)
        rgba[:] = art
        rgba[:, ::20] = 0  # separate sprites; all 19 tiles stay visible, as 8 + 8 + 3
        for x in (110, 510, 910):
            prior[20:40, x : x + 5] = 160
        dev = neural.torch.device("cuda")
        models = [self._net().to(dev)]
        mask, sizes = self._predict(models, rgba, prior, dev=dev)
        (full, _), all_sizes = self._predict(models, rgba, prior, dev=dev, return_std=True)
        self.assertEqual((sizes, all_sizes), ([8, 3], [8, 8, 3]))
        self.assertEqual(mask.tobytes(), full.tobytes())

    def test_build_and_review_version8_round_trip(self):
        s1, rgba1, _ = self._make_sheet("a", 0)
        s2, rgba2, _ = self._make_sheet("b", 4)
        _s3, rgba3, _ = self._make_sheet("c", 8)
        prior_map = {
            model.fingerprint(rgba1): np.zeros((96, 96), np.uint8),
            model.fingerprint(rgba2): np.zeros((96, 96), np.uint8),
        }
        # Give prior a tiny seed inside the cloak island so zero-island guard stays active
        for prior in prior_map.values():
            prior[20:30, 20:30] = 200
        out = self.root / "neural_test.npz"
        records = neural.build(
            out,
            [s1, s2],
            progress=lambda _: None,
            prior_map=prior_map,
            base=8,
            steps=4,
            batch_size=2,
            folds=2,
        )
        self.assertEqual(len(records), 2)
        self.assertEqual(model.profile_version(out), neural.VERSION)
        pred_held, _std_held, held = neural.predict_profile(
            out, rgba1, progress=lambda _: None, prior=prior_map[model.fingerprint(rgba1)], tta=True, return_std=True
        )
        self.assertTrue(held)
        self.assertEqual(pred_held.shape, (96, 96))
        # Zero-island guard preserves 0 on rejected neutral island
        self.assertEqual(int(pred_held[64:84, 60:84].sum()), 0)
        # Unseen sheet uses full 2-fold ensemble
        pred_new, held_new = neural.predict_profile(
            out, rgba3, progress=lambda _: None, prior=prior_map[model.fingerprint(rgba1)], tta=False
        )
        self.assertFalse(held_new)
        self.assertEqual(pred_new.shape, (96, 96))

    def test_safety_train_neural_standalone_promotes_fresh_profile(self):
        import safety

        s1, _, _ = self._make_sheet("s1", 0)
        s2, _, _ = self._make_sheet("s2", 4)
        target = self.root / "profiles" / "custom.npz"
        records = safety.train(
            target,
            [s1, s2],
            progress=lambda _: None,
            work=self.root,
            sheets=self.root,
            index=self.root / "absent.json",
            use_neural=True,
            standalone=True,
            steps=2,
        )
        self.assertEqual(len(records), 2)
        self.assertTrue(target.is_file())
        self.assertEqual(model.profile_version(target), neural.VERSION)

    def test_v8_residual_review_preserves_profile_stem_filter_state_and_motion_flag(self):
        from unittest.mock import patch

        import ui

        s1, _rgba1, _ = self._make_sheet("r1", 0)
        s2, _rgba2, _ = self._make_sheet("r2", 4)
        # Include >=64 soft edge pixels and adjacent visible 0-mask rim pixels per sheet
        # so edges.fit produces an edge expert and exercises ink_decisions.
        for src, shift in ((s1, 0), (s2, 4)):
            mp = model.mask_path(src)
            m = np.asarray(Image.open(mp).convert("L")).copy()
            m[16:18, 16 + shift : 56 + shift] = 0
            m[18:22, 16 + shift : 56 + shift] = 128
            Image.fromarray(m).save(mp)
        base_arc = self.root / "base.npz"
        model.build(base_arc, [s1, s2], progress=lambda _: None)

        # Build a residual v8 profile named "Gameplay.npz" embedding base_arc.
        v8_res = self.root / "Gameplay.npz"
        neural.build_residual(
            v8_res, [s1, s2], base_arc, progress=lambda _: None, base=8, steps=2, batch_size=2, folds=2
        )
        self.assertEqual(ui.profile_train_options(v8_res), {"use_neural": True, "standalone": False})
        self.assertEqual(ui.profile_train_options(base_arc), {"use_neural": False, "standalone": False})
        self.assertEqual(
            ui.profile_train_options(self.root / "missing.npz"),
            {"use_neural": False, "standalone": False},
        )

        # Standalone v8 profile should report standalone=True and motion_active=False.
        v8_solo = self.root / "Solo.npz"
        neural.build(v8_solo, [s1, s2], progress=lambda _: None, base=8, steps=2, batch_size=2, folds=2)
        self.assertEqual(ui.profile_train_options(v8_solo), {"use_neural": True, "standalone": True})
        solo_res = model.review(v8_solo, s1, progress=lambda _: None, use_decisions=False)
        self.assertFalse(solo_res.motion_active)

        # Verify v8 residual passes the outer profile stem ("Gameplay") to ink_decisions,
        # preserves rejected/unfiltered state from the base model, and respects refine_motion=False.
        seen_profile_names = []
        orig_ink_decisions = model.ink_decisions

        def spy_ink(known, profile_name):
            seen_profile_names.append(profile_name)
            return orig_ink_decisions(known, profile_name)

        fake_rejected = np.zeros((96, 96), dtype=bool)
        fake_rejected[64:84, 60:84] = True

        with (
            patch.object(model, "ink_decisions", side_effect=spy_ink),
            patch.object(model, "detect", return_value=fake_rejected),
            patch.object(model, "decisions", return_value={}),
        ):
            res = model.review(v8_res, s1, progress=lambda _: None, refine_motion=False)
        self.assertTrue(seen_profile_names)
        self.assertTrue(all(name == "Gameplay" for name in seen_profile_names))
        self.assertFalse(res.motion_active)
        self.assertIsNotNone(res.unfiltered)
        self.assertIsNotNone(res.baseline)
        self.assertEqual(int(res.proposal[64:84, 60:84].sum()), 0)

        # The base model must see the saved mask, and leaving out the rankings must not change the result.
        with patch.object(model, "_review_core", wraps=model._review_core) as core:
            full = model.review(v8_res, s1, progress=lambda _: None)
        self.assertEqual(core.call_count, 2)
        np.testing.assert_array_equal(core.call_args.kwargs["pair"][1], full.old)
        fast = model.review(
            v8_res, s1, progress=lambda _: None, pair=model.read_pair(s1), proposal_only=True
        )
        np.testing.assert_array_equal(fast.proposal, full.proposal)
        self.assertTrue(full.tiles)
        self.assertIsNone(fast.color_checks)

    def test_v8_residual_review_enforces_rectangle_exclusion_on_neural_additions(self):
        from unittest.mock import patch

        from feedback import identity

        s1, rgba1, _ = self._make_sheet("rect1", 0)
        s2, _rgba2, _ = self._make_sheet("rect2", 4)
        base_arc = self.root / "base.npz"
        model.build(base_arc, [s1, s2], progress=lambda _: None)
        v8_res = self.root / "Gameplay.npz"
        neural.build_residual(
            v8_res, [s1, s2], base_arc, progress=lambda _: None, base=8, steps=2, batch_size=2, folds=2
        )

        # Cloak island spans y=16..56, x=16..56 (40x40). Exclude right half rect [20, 0, 40, 40].
        patch_rgba = rgba1[16:56, 16:56]
        island = patch_rgba[:, :, 3] > 0
        key = identity(patch_rgba, island)
        known = {
            key: {
                "size": [40, 40, int(island.sum())],
                "rect": [20, 0, 40, 40],
                "reason": "Exclude right half of merged sprite",
            }
        }
        # Base predicts ONLY the left half (so base apply_feedback skips the right rect!),
        # while the neural model adds coverage into the excluded right half.
        base_pred = np.zeros((96, 96), np.uint8)
        base_pred[16:56, 16:36] = 220
        neural_pred = base_pred.copy()
        neural_pred[16:56, 36:56] = 200

        with (
            patch.object(model, "decisions", return_value=known),
            patch.object(model, "detect", return_value=None),
            patch.object(model, "predict", return_value=base_pred),
            patch.object(neural, "predict_profile", return_value=(neural_pred.copy(), True)),
        ):
            res = model.review(v8_res, s1, progress=lambda _: None, refine_edges=False)

        # Excluded rectangle must be zeroed in final proposal, preserved in unfiltered, and counted.
        self.assertEqual(int(res.proposal[16:56, 36:56].sum()), 0)
        self.assertGreater(int(res.proposal[16:56, 16:36].sum()), 0)
        self.assertIsNotNone(res.unfiltered)
        self.assertEqual(int(res.unfiltered[16:56, 36:56].max()), 200)
        self.assertEqual(res.reviewed_matches, 1)

    def test_ui_render_difference_mode_without_saved_mask_does_not_raise(self):
        import ui

        rgba = np.full((8, 8, 4), [140, 70, 75, 255], np.uint8)
        proposal = np.full((8, 8), 200, np.uint8)
        out = ui.render(rgba, None, proposal, proposal, "Difference")
        self.assertEqual(out.shape, (8, 8, 3))
        self.assertEqual(out.dtype, np.uint8)

    def test_train_single_fold_enables_grad_scaler_and_handles_overflow_skip(self):
        from unittest.mock import MagicMock, patch

        _s1, rgba1, mask1 = self._make_sheet("g1", 0)
        crops = neural.extract_sheet_windows(rgba1, mask1, np.random.default_rng(1))

        # Step 1: overflow (scale drops 65536 -> 32768) => skip sched.step() and EMA update.
        # Step 2: normal step (scale stays 32768) => run sched.step() and EMA update.
        scale_seq = iter([65536.0, 32768.0, 32768.0, 32768.0])
        fake_scaler = MagicMock()
        fake_scaler.is_enabled.return_value = True
        fake_scaler.get_scale.side_effect = lambda: next(scale_seq)
        fake_scaler.scale.side_effect = lambda loss: loss
        step_calls = [0]

        def fake_step(opt):
            step_calls[0] += 1
            if step_calls[0] == 2:
                opt.step()

        fake_scaler.step.side_effect = fake_step

        fake_dev = MagicMock()
        fake_dev.type = "cuda"

        orig_to = neural.torch.Tensor.to
        orig_mod_to = neural.nn.Module.to

        def cpu_tensor_to(tensor, *args, **kwargs):
            if args and args[0] is fake_dev:
                return tensor
            return orig_to(tensor, *args, **kwargs)

        def cpu_mod_to(mod, *args, **kwargs):
            if args and args[0] is fake_dev:
                return mod
            return orig_mod_to(mod, *args, **kwargs)

        class _NoopCtx:
            def __enter__(self):
                return None

            def __exit__(self, *args):
                return False

        sched_steps = []
        orig_sched_step = neural.torch.optim.lr_scheduler.CosineAnnealingLR.step

        def spy_sched_step(self_sched, *args, **kwargs):
            sched_steps.append(True)
            return orig_sched_step(self_sched, *args, **kwargs)

        with (
            patch.object(neural.torch.cuda, "is_bf16_supported", return_value=False),
            patch.object(neural.torch.cuda, "empty_cache"),
            patch.object(neural.torch.amp, "GradScaler", return_value=fake_scaler) as gs_cls,
            patch.object(neural.torch.amp, "autocast", return_value=_NoopCtx()),
            patch.object(neural.torch.Tensor, "to", cpu_tensor_to),
            patch.object(neural.nn.Module, "to", cpu_mod_to),
            patch.object(neural.torch.optim.lr_scheduler.CosineAnnealingLR, "step", spy_sched_step),
        ):
            neural._train_single_fold(
                crops,
                base=8,
                residual=False,
                steps=2,
                batch_size=2,
                lr=1e-3,
                seed=7,
                dev=fake_dev,
            )

        gs_cls.assert_called_once_with("cuda", enabled=True)
        self.assertEqual(fake_scaler.scale.call_count, 2)
        self.assertEqual(fake_scaler.unscale_.call_count, 2)
        self.assertEqual(fake_scaler.step.call_count, 2)
        self.assertEqual(fake_scaler.update.call_count, 2)
        # Constructor calls step() once + 1 non-overflow training step = 2 (step 1 overflow was skipped!).
        self.assertEqual(len(sched_steps), 2)

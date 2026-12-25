import tempfile
import unittest
from pathlib import Path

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
        feats = neural.make_features(rgba)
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

    def test_build_and_review_version8_round_trip(self):
        s1, rgba1, _ = self._make_sheet("a", 0)
        s2, rgba2, _ = self._make_sheet("b", 4)
        s3, rgba3, _ = self._make_sheet("c", 8)
        prior_map = {
            model.fingerprint(rgba1): np.zeros((96, 96), np.uint8),
            model.fingerprint(rgba2): np.zeros((96, 96), np.uint8),
        }
        # Give prior a tiny seed inside the cloak island so zero-island guard stays active
        for k in prior_map:
            prior_map[k][20:30, 20:30] = 200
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
        pred_held, std_held, held = neural.predict_profile(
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

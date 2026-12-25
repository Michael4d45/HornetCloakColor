import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import benchmarking
import model
import numpy as np
import safety
from feedback import decisions, identity
from holdout import Holdout
from PIL import Image


class BenchmarkTests(unittest.TestCase):
    def test_guarded_candidate_replaces_profile_only_after_clean_comparison(self):
        self.profile.write_bytes(b"live")
        report = self.root / "result.json"

        def train(candidate, sources, progress):
            candidate.parent.mkdir(parents=True)
            candidate.write_bytes(b"new")
            return {"trained": True}

        with (
            patch.object(safety, "build", side_effect=train),
            patch.object(safety, "training_paths", return_value=[]),
            patch.object(safety, "discover", return_value=[]),
            patch.object(safety, "audit", return_value={}),
            patch.object(benchmarking, "run", return_value=report),
        ):
            for delta, spill in [
                ({"soft_iou": -1e-8}, 0),
                ({"worst_color_mae": 1e-8}, 0),
                ({"tint_mae": 1e-8}, 0),
                ({}, 0.01),
                ({}, 0),
            ]:
                report.write_text(
                    json.dumps(
                        {
                            "changes": {"pose": {"tint_mae": 0, **delta}},
                            "summary": {"negative_spill_px": spill},
                        }
                    )
                )
                if delta or spill:
                    with self.assertRaisesRegex(ValueError, "unchanged"):
                        benchmarking.guarded_build(self.profile, [], report, work=self.root)
                    self.assertEqual(self.profile.read_bytes(), b"live")
                else:
                    benchmarking.guarded_build(self.profile, [], report, work=self.root)
                    self.assertEqual(self.profile.read_bytes(), b"new")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / "held-original.png"
        self.profile = self.root / "candidate.npz"
        self.rgba = np.zeros((12, 16, 4), np.uint8)
        self.rgba[3:8, 4:9] = [125, 60, 80, 255]
        self.rgba[4:7, 5:8] = 0
        self.rgba[5, 6] = [240, 30, 150, 255]  # Separate sprite in the hole.
        patch_rgba = self.rgba[3:8, 4:9]
        self.island = patch_rgba[:, :, 3] > 0
        self.island[2, 2] = False
        self.mask = np.uint8(self.island) * 255
        self.case = {
            "name": "test",
            "box": [4, 3, 9, 8],
            "area": 16,
            "sprite": identity(patch_rgba, self.island),
            "mask": model.fingerprint(self.mask),
        }
        self.sheet = {
            "source": self.source.name,
            "rgba": model.fingerprint(self.rgba),
            "cases": [self.case],
        }
        (self.root / "cases.json").write_text(json.dumps([self.sheet]))
        Image.fromarray(self.mask).save(self.root / "test.png")
        self.holdout = Holdout(self.root)
        self.save(self.source, self.rgba)

    def save(self, path, rgba):
        Image.fromarray(rgba).save(path)
        Image.fromarray(rgba[:, :, 3]).save(model.mask_path(path))
        return path

    def test_training_excludes_entire_sheet_alias_and_repacked_island(self):
        alias = self.save(self.root / "alias-original.png", self.rgba)
        repacked = self.save(self.root / "move-original.png", np.roll(self.rgba, 3, axis=1))
        altered = self.rgba.copy()
        altered[3, 4] = [20, 30, 0, 255]
        other = self.save(self.root / "other-original.png", altered)
        with patch.object(model, "Holdout", return_value=self.holdout):
            with self.assertRaisesRegex(ValueError, "outside the benchmark"):
                model.build(self.profile, [self.source, alias, repacked], lambda _: None)
            with (
                patch.object(model, "fit") as fit,
                patch.object(model.edges, "fit", return_value=None),
            ):
                fit.return_value.model_to_string.return_value = "stub"
                records = model.build(
                    self.profile, [self.source, alias, repacked, other], lambda _: None
                )
        self.assertEqual(list(records), [model.fingerprint(altered)])
        with np.load(self.profile, allow_pickle=False) as profile:
            self.holdout.check_profile(profile)
            self.assertIn("motion_" + model.fingerprint(altered), profile.files)
            self.assertNotIn("motion_" + model.fingerprint(self.rgba), profile.files)
            self.assertEqual(sum(key.startswith("edges_") for key in profile.files), 1)
            self.assertEqual(sum(key.startswith("regions_") for key in profile.files), 1)

    def test_rejects_old_or_contaminated_profile(self):
        with self.assertRaisesRegex(ValueError, "Rebuild"):
            self.holdout.check_profile({"records": "{}"})
        with self.assertRaisesRegex(ValueError, "artwork"):
            self.holdout.check_profile(
                {"records": json.dumps({self.sheet["rgba"]: {}}), "holdout": self.holdout.version}
            )

    def test_frozen_label_and_island_ignore_live_mask_and_other_sprites(self):
        np.savez(self.profile, records="{}", holdout=self.holdout.version)
        Image.new("L", (16, 12), 123).save(model.mask_path(self.source))
        result = model.Review(
            self.source, "candidate", self.rgba, None, self.rgba[:, :, 3], False, None, []
        )
        with (
            patch.object(benchmarking, "Holdout", return_value=self.holdout),
            patch.object(benchmarking, "review", return_value=result) as predict,
        ):

            def run(against=None):
                return benchmarking.run(
                    self.profile,
                    work=self.root,
                    sheets=self.root,
                    against=against,
                    progress=lambda _: None,
                )

            report = run()
            self.assertFalse(predict.call_args.kwargs["use_decisions"])
            stats = json.loads(report.read_text())["cases"]["test"]
            self.assertEqual(stats["soft_iou"], 1)
            self.assertEqual(stats["added"], 0)
            self.assertTrue(report.with_suffix(".colors.png").exists())
            self.assertEqual(stats["worst_color_mae"], 0)
            with self.assertRaisesRegex(ValueError, "separate baseline"):
                run(report)
            baseline = self.root / "baseline.json"
            report.rename(baseline)
            result.proposal = np.zeros((12, 16), np.uint8)
            current = json.loads(run(baseline).read_text())
            self.assertEqual(current["changes"]["test"]["soft_iou"], -1)
            self.assertGreater(current["changes"]["test"]["worst_color_mae"], 0)
            legacy = json.loads(baseline.read_text())
            del legacy["cases"]["test"]["worst_color_mae"]
            baseline.write_text(json.dumps(legacy))
            self.assertNotIn(
                "worst_color_mae", json.loads(run(baseline).read_text())["changes"]["test"]
            )
            Image.new("L", (5, 5)).save(self.root / "test.png")
            with self.assertRaisesRegex(ValueError, "Changed benchmark mask"):
                run()
            self.rgba[3, 4] = 0
            with self.assertRaisesRegex(ValueError, "artwork"):
                run()

    def test_negatives_report_fractional_spill_separately(self):
        pred = np.full((5, 5), 64, np.uint8)
        score = benchmarking.measure(self.rgba[3:8, 4:9], self.island, self.mask * 0, pred)
        self.assertIsNone(score["soft_iou"])
        self.assertGreater(score["tint_mae"], 0)
        summary = benchmarking.summarize([score])
        self.assertAlmostEqual(summary["negative_spill_px"], 16 * 64 / 255)
        self.assertIsNone(summary["soft_iou"])

    def test_packaged_references_are_unique_and_have_no_remembered_decisions(self):
        holdout = Holdout()
        sprites = set(decisions())
        names = set()
        for sheet in holdout.sheets:
            for case in sheet["cases"]:
                self.assertNotIn(case["sprite"], sprites)
                sprites.add(case["sprite"])
                self.assertNotIn(case["name"], names)
                names.add(case["name"])
                with Image.open(holdout.folder / (case["name"] + ".png")) as image:
                    self.assertEqual(model.fingerprint(np.asarray(image)), case["mask"])
        self.assertTrue(names)

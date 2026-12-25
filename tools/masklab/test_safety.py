import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import safety


class SafetyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profile = self.root / "Example.npz"
        self.profile.write_bytes(b"current")
        self.source = self.root / "pose-original.png"
        self.source.write_bytes(b"original")
        self.index = self.root / "unused.json"
        self.art = np.full((4, 7, 4), [180, 60, 80, 255], np.uint8)
        self.art[:, 3] = 0
        self.label = np.zeros((4, 7), np.uint8)
        self.label[0, 0] = 125
        self.label[1, 1] = self.label[2, 5] = 255

    def test_local_loss_cannot_hide_in_another_sprite(self):
        old = self.label.copy()
        old[1, 1] = 0
        new = self.label.copy()
        new[0, 3] = 255
        new[2, 5] = 254
        rows = safety.compare_sprites(self.art, self.label, old, new)
        self.assertEqual([r["pixels"] for r in rows], [1, 1])
        self.assertFalse(rows[0]["worse"])
        self.assertIn("tint", rows[1]["worse"])

    def test_translucent_loss_cannot_hide_inside_a_better_pose(self):
        self.art[0, 0, 3] = 100
        old = self.label.copy()
        old[1, 1] = 0
        new = self.label.copy()
        new[0, 0] = 100
        (row,) = safety.compare_sprites(self.art, self.label, old, new)
        self.assertLess(row["delta"]["mask"], 0)
        self.assertIn("translucent", row["worse"])
        self.assertIn("soft", row["worse"])

    def exercise(self, **kwargs):
        def build(path, *_):
            self.assertEqual(self.profile.read_bytes(), b"current")
            path.parent.mkdir(parents=True)
            path.write_bytes(b"candidate")
            return {"key": True}

        report = self.root / "benchmark.json"
        report.write_text(
            json.dumps({"summary": {"negative_spill_px": 0}, "changes": {"a": {"tint_mae": 0}}})
        )
        with (
            patch.object(safety, "build", side_effect=build),
            patch.object(safety.bench, "run", return_value=report),
            patch.object(safety, "training_paths", return_value=[self.source]),
            patch.object(safety, "audit", **kwargs),
        ):
            return safety.train(
                self.profile,
                [self.source],
                lambda _: None,
                work=self.root,
                sheets=self.root,
                index=self.index,
            )

    def test_regression_or_animation_flag_rejects_whole_replacement(self):
        for result in ({"worse_sprites": 1}, {"new_flags": [{"flags": ["local"]}]}):
            with self.assertRaisesRegex(ValueError, "unchanged"):
                self.exercise(return_value=result)
            self.assertEqual(self.profile.read_bytes(), b"current")
        self.assertEqual(self.exercise(return_value={}), {"key": True})
        self.assertEqual(self.profile.read_bytes(), b"candidate")
        reports = [json.loads(p.read_text()) for p in self.root.rglob("checks.json")]
        self.assertCountEqual([r["status"] for r in reports], ["rejected", "rejected", "promoted"])
        for backup in self.root.rglob("previous/Example.npz"):
            self.assertEqual(backup.read_bytes(), b"current")

    def test_interrupted_checks_and_changed_inputs_fail_closed(self):
        with self.assertRaises(OSError):
            self.exercise(side_effect=OSError("missing"))

        def change(*_):
            self.source.write_bytes(b"updated")
            return {}

        with self.assertRaisesRegex(ValueError, "changed"):
            self.exercise(side_effect=change)
        self.assertEqual(self.profile.read_bytes(), b"current")

    def test_missing_previous_label_blocks_validation(self):
        with (
            patch.object(safety, "training_paths", return_value=[self.source]),
            patch.object(safety, "read_pair", return_value=(self.art, None)),
            self.assertRaisesRegex(ValueError, "mask unavailable"),
        ):
            safety.audit("old", "new", [self.source], self.root, self.index, lambda _: None)

    def test_new_custom_profile_without_stock_artwork_still_trains(self):
        def build(path, *_):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"new")
            return {"key": True}

        new = self.root / "new.npz"
        with (
            patch.object(safety, "build", side_effect=build),
            patch.object(safety.bench, "run") as check,
        ):
            safety.train(
                new,
                [self.source],
                lambda _: None,
                work=self.root,
                sheets=self.root,
                index=self.index,
            )
            check.assert_not_called()
        report = next(self.root.rglob("checks.json"))
        self.assertIn("benchmark_skipped", json.loads(report.read_text()))
        self.assertEqual(new.read_bytes(), b"new")

    def test_audit_detects_new_animation_flags_without_counting_existing_ones(self):
        frames = [
            {"sheet": self.source.name, "box": [i, 0, i + 3, 4], "origin": [0, 0]} for i in (0, 4)
        ]
        clip = {"name": "pose", "frames": frames, "fps": 24}
        self.index.write_text(json.dumps({"clips": [clip]}))
        old = np.full_like(self.label, 255)
        new = old.copy()
        new[:, 4:] = 0
        with (
            patch.object(safety, "training_paths", return_value=[]),
            patch.object(safety, "read_pair", return_value=(self.art, self.label)),
            patch.object(
                safety,
                "review",
                side_effect=[SimpleNamespace(proposal=m) for m in (old, new, new, new)],
            ),
        ):

            def audit():
                return safety.audit(
                    "old", "new", [self.source], self.root, self.index, lambda _: None
                )

            self.assertTrue(audit()["new_flags"])
            self.assertFalse(audit()["new_flags"])

    def test_retrain_without_stock_artwork_requires_benchmark_for_benchmarked_profiles_only(self):
        def build_npz(tag):
            def _build(path, *_):
                path.parent.mkdir(parents=True)
                np.savez(path, version=7, records="{}", tag=tag)
                return {"key": True}

            return _build

        # 1. Existing benchmarked live profile MUST NOT bypass the benchmark when stock sheets are missing.
        benchmarked = self.root / "benchmarked.npz"
        np.savez(benchmarked, version=7, records="{}", tag="live")
        live_before = benchmarked.read_bytes()
        with (
            patch.object(safety, "build", side_effect=build_npz("cand")),
            patch.object(safety, "training_paths", return_value=[self.source]),
            patch.object(safety, "audit", return_value={"worse_sprites": 0, "new_flags": []}),
            self.assertRaises((FileNotFoundError, ValueError)),
        ):
            safety.train(
                benchmarked,
                [self.source],
                lambda _: None,
                work=self.root,
                sheets=self.root,
                index=self.index,
            )
        self.assertEqual(benchmarked.read_bytes(), live_before)

        # 2. Custom profile created without stock sheets records unbenchmarked=True and can be retrained
        # without stock sheets while still running full sprite/animation audits.
        custom = self.root / "custom_skin.npz"
        with (
            patch.object(safety, "build", side_effect=build_npz("v1")),
            patch.object(safety.bench, "run") as bench_run,
        ):
            safety.train(
                custom,
                [self.source],
                lambda _: None,
                work=self.root,
                sheets=self.root,
                index=self.index,
            )
            bench_run.assert_not_called()
        with np.load(custom, allow_pickle=False) as saved:
            self.assertTrue(bool(saved["unbenchmarked"]))

        with (
            patch.object(safety, "build", side_effect=build_npz("v2")),
            patch.object(safety, "training_paths", return_value=[self.source]),
            patch.object(safety.bench, "run") as bench_run,
            patch.object(safety, "audit", return_value={"worse_sprites": 0, "new_flags": []}) as audit,
        ):
            safety.train(
                custom,
                [self.source],
                lambda _: None,
                work=self.root,
                sheets=self.root,
                index=self.index,
            )
            bench_run.assert_not_called()
            audit.assert_called_once()
        with np.load(custom, allow_pickle=False) as saved:
            self.assertEqual(str(saved["tag"]), "v2")
            self.assertTrue(bool(saved["unbenchmarked"]))

    def test_audit_resolves_symlinked_and_relative_paths(self):
        link = self.root / "alias_dir"
        link.symlink_to(self.root, target_is_directory=True)
        aliased_source = link / self.source.name
        frames = [
            {"sheet": self.source.name, "box": [i, 0, i + 3, 4], "origin": [0, 0]} for i in (0, 4)
        ]
        self.index.write_text(json.dumps({"clips": [{"name": "pose", "frames": frames, "fps": 24}]}))
        with (
            patch.object(safety, "training_paths", return_value=[self.source]),
            patch.object(safety, "read_pair", return_value=(self.art, self.label)),
            patch.object(
                safety,
                "review",
                side_effect=[SimpleNamespace(proposal=self.label), SimpleNamespace(proposal=self.label)],
            ),
        ):
            res = safety.audit("old", "new", [aliased_source], self.root, self.index, lambda _: None)
        self.assertEqual(res["worse_sprites"], 0)
        self.assertEqual(res["new_flags"], [])

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import model
import numpy as np
import safety
from PIL import Image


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


class IdenticalSheetTests(unittest.TestCase):
    """Reusing an answer for identical sheets must report what separate checks of each would."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sheets = self.root / "sheets"
        self.index = self.root / "clips.json"
        self.art = np.full((48, 72, 4), [80, 80, 80, 255], np.uint8)
        self.art[10:38, 12:56, :3] = [150, 40, 65]
        self.art[:5, :, 3] = 0
        self.mask = np.zeros((48, 72), np.uint8)
        self.mask[10:38, 12:56] = 255

    def sheet(self, name, *, shift=0, art=None, mask=None, folder="sheets"):
        source = self.root / folder / (name + "-original.png")
        source.parent.mkdir(exist_ok=True)
        art, mask = self.art if art is None else art, self.mask if mask is None else mask
        Image.fromarray(np.roll(art, shift, axis=1)).save(source)
        Image.fromarray(np.roll(mask, shift, axis=1)).save(model.mask_path(source))
        return source

    def build_regressed(self, target, *_):
        """Train on swapped labels, so the profile marks background and misses the cloak."""
        sources = [
            self.sheet(str(k), shift=k, mask=255 - self.mask, folder="wrong") for k in (5, 6)
        ]
        return model.build(target, sources, lambda _: None)

    def audit(self, paths, previous="old", candidate="new"):
        return safety.audit(previous, candidate, paths, self.sheets, self.index, lambda _: None)

    def test_copies_match_separate_audits(self):
        other = self.mask.copy()
        other[10:20, 12:56] = 128
        padding = self.mask.copy()
        padding[0, 0] = 9
        hidden = self.art.copy()
        hidden[0, 0, 0] = 1
        recolored = self.art.copy()
        recolored[20, 20] = [90, 90, 90, 255]
        paths = [
            self.sheet("c1", art=recolored),  # same mask, different artwork
            self.sheet("b1", art=hidden),  # differs only under zero alpha
            self.sheet("a1"),
            self.sheet("a2"),
            self.sheet("a3"),
            self.sheet("a3b", mask=padding),  # saved mask differs only under zero alpha
            self.sheet("a4", mask=other),  # same artwork, different saved mask
            self.sheet("a5", mask=np.zeros_like(other)),  # same artwork, not labelled
            self.sheet("a6", mask=other),
            self.sheet("d1", shift=1),
            self.sheet("e1"),  # another copy of the first sheet, away from the others
        ]
        # The previous profile holds the copied sheet out as training data. The candidate does not.
        previous = self.root / "previous" / "Example.npz"
        candidate = self.root / "candidate" / "Example.npz"
        model.build(previous, [paths[2], paths[9]], lambda _: None)
        self.build_regressed(candidate)
        separate = [self.audit([p], previous, candidate) for p in paths]
        with patch.object(safety, "review", wraps=model.review) as review:
            result = self.audit(paths, previous, candidate)
        self.assertEqual(result["sheets"], [row for r in separate for row in r["sheets"]])
        labelled = [str(p.resolve()) for p in paths if p != paths[7]]
        self.assertEqual([row["source"] for row in result["sheets"]], labelled)
        self.assertEqual(result["worse_sprites"], sum(r["worse_sprites"] for r in separate))
        self.assertEqual(result["worse_sprites"], len(labelled))
        # Only a2, a3 and a6 match the sheet checked before them. The unlabelled a5 is skipped.
        checked = [Path(c.args[1]).name[:2] for c in review.call_args_list]
        self.assertEqual(sorted(checked), sorted(["a1", "a3", "a4", "b1", "c1", "d1", "e1"] * 2))
        for call in review.call_args_list:
            self.assertEqual(call.kwargs.keys(), {"pair", "proposal_only"})  # same settings as Predict
            for given, saved in zip(call.kwargs["pair"], model.read_pair(call.args[1])):
                np.testing.assert_array_equal(given, saved)

    def test_animation_flags_come_from_the_frames_of_each_copy(self):
        a, b = self.sheet("a"), self.sheet("b")
        blank = self.sheet("c", mask=np.zeros_like(self.mask))
        clips = [
            {
                "name": source.name,
                "fps": 24,
                "frames": [
                    {"sheet": source.name, "box": [x, 5, x + 30, 48], "origin": [0, 0]}
                    for x in boxes
                ],
            }
            for source, boxes in ((a, (1, 2)), (b, (0, 40)), (blank, (0, 40)))
        ]
        self.index.write_text(json.dumps({"clips": clips}))

        def review(profile, *_, pair, **__):
            # Only the candidate drops the cloak on the right side.
            mask = np.where(pair[0][:, :, 3] > 0, np.uint8(255), np.uint8(0))
            if profile == "new":
                mask[:, 40:] = 0
            return SimpleNamespace(proposal=mask)

        with (
            patch.object(safety, "training_paths", return_value=[]),
            patch.object(safety, "review", side_effect=review),
        ):
            result = self.audit([a, b, blank])
        self.assertEqual([Path(r["source"]).name for r in result["sheets"]], [a.name, b.name])
        self.assertEqual({f["clip"] for f in result["new_flags"]}, {b.name, blank.name})
        self.index.write_text(json.dumps({"clips": clips, "sizes": {b.name: [1, 1]}}))
        with (
            patch.object(safety, "training_paths", return_value=[]),
            patch.object(safety, "review", side_effect=review),
            self.assertRaisesRegex(ValueError, "Outdated animation index"),
        ):
            self.audit([a, b, blank])

    def test_broken_copy_still_blocks_validation(self):
        copies = [self.sheet(name) for name in "abc"]
        mask = model.mask_path(copies[1])
        good = {p: p.read_bytes() for p in (copies[1], mask)}

        def check(message, required=()):
            with (
                patch.object(safety, "training_paths", return_value=required),
                patch.object(
                    safety, "review", return_value=SimpleNamespace(proposal=self.mask)
                ) as review,
                self.assertRaisesRegex((OSError, ValueError), message),
            ):
                self.audit(copies)
            self.assertEqual(review.call_count, 2)  # the first copy was fine
            for path, data in good.items():
                path.write_bytes(data)

        copies[1].write_bytes(b"")
        check("cannot identify")
        Image.fromarray(self.mask[:-1]).save(mask)
        check("Size mismatch")
        mask.unlink()
        check("mask unavailable", required=[copies[1]])

    def test_regressed_candidate_is_rejected_with_every_copy_listed(self):
        paths = [*(self.sheet(name) for name in "abc"), self.sheet("d", shift=1)]
        live = self.root / "Example.npz"

        def train():
            safety.train(
                live,
                paths,
                lambda _: None,
                work=self.root / "work",
                sheets=self.sheets,
                index=self.index,
            )

        train()
        before = live.read_bytes()
        with (
            patch.object(safety, "build", side_effect=self.build_regressed),
            self.assertRaisesRegex(ValueError, "Profile unchanged"),
        ):
            train()
        self.assertEqual(live.read_bytes(), before)
        report = json.loads(max((self.root / "work").rglob("checks.json")).read_text())
        self.assertEqual(report["status"], "rejected")
        self.assertEqual([r["source"] for r in report["sheets"]], [str(p.resolve()) for p in paths])
        self.assertEqual(report["worse_sprites"], len(paths))
        train()  # an unchanged retrain still passes

"""Exercise motion checks and playback export without game files or UnityPy."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from animation import analyze, atlas_point, key, read_clips, run, transitions, unpack
from animation_index import frame_info, numbered
from PIL import Image


def frame(i, origin=(0, 0)):
    return {
        "name": str(i),
        "sheet": "test-original.png",
        "box": [32 * i, 0, 32 * i + 32, 32],
        "origin": list(origin),
    }


def pixels():
    rgba = np.zeros((32, 32, 4), np.uint8)
    rgba[4:28, 4:28] = [140, 34, 55, 255]
    return rgba, rgba[:, :, 3].copy()


class AnimationTests(unittest.TestCase):
    def compare(self, first, second, origin=(0, 0)):
        a, b = frame(0), frame(1, origin)
        clips = [{"name": "jump", "frames": [a, b]}]
        result = analyze(clips, {key(a): first, key(b): second}, lambda s: None)[0]
        return result["transitions"][0]

    def test_loss_and_no_saved_reference(self):
        rgba, m = pixels()
        t = self.compare((rgba, m, m), (rgba, None, m * 0))
        self.assertNotIn("saved", t)
        self.assertIn("local", t["prediction"]["flags"])
        self.assertGreater(t["score"], 100)
        self.assertEqual(t["prediction"]["delta"]["coverage"], -1)
        self.assertGreaterEqual(t["prediction"]["match"]["point"][0], 32)

    def test_confidence_ignores_new_art_and_alpha_zero(self):
        rgba, m = pixels()
        flash = rgba.copy()
        flash[m > 0] = [255, 255, 255, 255]
        t = self.compare((rgba, m, None), (flash, m * 0, None))
        self.assertIsNone(t["saved"]["match"])
        t = self.compare((rgba, m, None), (rgba, np.full_like(m, 255), None))
        self.assertEqual(t["score"], 0)

    def test_pigment_check_distinguishes_fading_stroke_and_mask_loss(self):
        first, m = pixels()
        first[m > 0] = [245, 228, 230, 255]
        second = first.copy()
        second[m > 0] = [240, 232, 234, 255]
        for target, faded in ((first, False), (second, True)):
            change = self.compare((first, m, None), (target, m * 0, None))["saved"]
            self.assertIn("local", change["flags"])
            raw = change["match"]["score"]
            stable = change["match"]["stable_pigment_score"]
            self.assertGreater(raw, 12)
            if faded:
                self.assertLess(stable, 1)
            else:
                self.assertEqual(stable, raw)

    def test_pivot_compensates_for_trim(self):
        rgba, m = pixels()
        t = self.compare(
            (rgba, m, None), (np.roll(rgba, 3, axis=1), np.roll(m, 3, axis=1), None), (-3, 0)
        )
        self.assertEqual(t["saved"]["match"]["score"], 0)

    def test_alpha_scales_impact_once(self):
        rgba, m = pixels()

        def score():
            return self.compare((rgba, m, m * 0), (rgba, m * 0, m * 0))

        full = score()
        rgba[m > 0, 3] = 128
        half = score()
        self.assertAlmostEqual(half["score"] / full["score"], 128 / 255, places=4)
        self.assertEqual(half["prediction"]["match"]["score"], 0)

    def test_loop_start_and_one_shot(self):
        c = {"frames": [frame(i) for i in range(3)]}
        self.assertEqual(transitions(c), [(0, 1), (1, 2)])
        self.assertEqual(transitions(dict(c, loop=1))[-1], (2, 1))
        self.assertEqual(transitions(dict(c, loop=0))[-1], (2, 0))

    def test_packed_frame_and_inverse(self):
        d = {
            "name": "turned",
            "texelSize": {"x": 0.5, "y": 0.5},
            "positions": [{"x": x, "y": y} for x, y in ((-1, 0), (1, 0), (-1, 1), (1, 1))],
            "uvs": [
                {"x": x, "y": y} for x, y in ((0.25, 0.25), (0.25, 0.75), (0.5, 0.25), (0.5, 0.75))
            ],
        }
        f = frame_info(d, "atlas", (8, 8))
        self.assertEqual(f["origin"], [-2, -2])
        atlas = np.arange(64).reshape(8, 8)
        crop = unpack(atlas, f)
        self.assertEqual(crop.shape, (2, 4))
        self.assertEqual(crop[0, 0], atlas[5, 3])
        for (y, x), v in np.ndenumerate(crop):
            col, row = atlas_point(f, x, y)
            self.assertEqual(v, atlas[row, col])

    def test_numbered_requires_contiguous_sequence(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)
            for i in (1, 3, 2):
                Image.new("RGBA", (8, 8)).save(p / f"move{i:04d}-original.png")
                self.assertEqual(len(list(numbered(p, p))), int(i == 2))

    def test_offline_review_is_read_only(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)
            rgba, m = pixels()
            source = p / "test-original.png"
            mask = p / "test.png"
            Image.fromarray(np.hstack([rgba] * 3)).save(source)
            Image.fromarray(np.hstack([m, m * 0, m])).save(mask)
            old = mask.read_bytes()
            entry = {"name": "Jump</script>", "fps": 24, "frames": [frame(i) for i in range(3)]}
            index = p / "clips.json"
            index.write_text(json.dumps({"clips": [entry, dict(entry, name="Other")]}))
            with self.assertRaisesRegex(ValueError, "No matching"):
                read_clips(index, ["unknown"])
            path = run(index, limit=1, sheets=p, work=p, progress=lambda s: None)
            self.assertEqual(old, mask.read_bytes())
            html = path.read_text()
            self.assertNotIn("Jump</script>", html)
            self.assertIn(r"Jump\u003c/script>", html)
            self.assertNotIn("Other", html)
            self.assertNotIn("__REPORT__", html)
            clips = json.loads(path.with_name("audit.json").read_text())["clips"]
            self.assertEqual(len(clips), 2)
            self.assertGreater(clips[0]["score"], 0)
            self.assertEqual(clips[0]["frames"][1]["saved"]["pink"], 1)

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import colors
import cv2
import numpy as np
import ui
from model import Review

MODES = (
    "Original",
    "Existing",
    "Before edges",
    "Before filter",
    "Prediction",
    "Difference",
    "Draft",
    "Draft mask",
)
TINTS = ("Overlay", "Cyan", *colors.CHECKS)


class Value:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class DrawTests(unittest.TestCase):
    """Displayed pixels must match resizing every layer first and compositing afterwards."""

    def setUp(self):
        self.rng = np.random.default_rng(7)
        shown = patch.object(ui.ImageTk, "PhotoImage", side_effect=lambda image: np.array(image))
        shown.start()
        self.addCleanup(shown.stop)
        self.desk = self.make_desk(self.review(60, 90), 200, 150)

    def review(self, height, width):
        def mask():
            return self.rng.integers(0, 256, (height, width), np.uint8)

        rgba = self.rng.integers(0, 256, (height, width, 4), np.uint8)
        rgba[: height // 3, :, 3] = 0
        rgba[height // 2 :, :, 3] = 255
        return Review(
            Path("sheet.png"),
            "Test",
            rgba,
            mask(),
            mask(),
            False,
            None,
            [],
            unfiltered=mask(),
            filtered_tiles=[],
            coarse=mask(),
        )

    def make_desk(self, result, width, height):
        desk = ui.Desk.__new__(ui.Desk)
        desk.canvas = Mock()
        desk.canvas.winfo_width.return_value = width
        desk.canvas.winfo_height.return_value = height
        desk.shrunk, desk.shrunk_view = [], None
        desk.history, desk.busy = [], False
        desk.views = {mode: Mock() for mode in MODES}
        desk.recover = desk.change_toggle = Mock()
        for name in ("status", "summary", "position", "changes"):
            setattr(desk, name, Value(""))
        desk.mode, desk.tint = Value("Draft"), Value("Overlay")
        desk.tool, desk.radius = Value("Pan"), Value(3)
        desk.open(result)
        return desk

    def expected(self, desk):
        """The straightforward order: one resize per layer, one composite over the viewport."""
        s, r, mode = desk.scale, desk.result, desk.mode.get()
        height, width = desk.draft.shape
        x, y = max(0, int(-desk.left / s)), max(0, int(-desk.top / s))
        right = min(width, int((desk.canvas.winfo_width() - desk.left) / s) + 1)
        bottom = min(height, int((desk.canvas.winfo_height() - desk.top) / s) + 1)
        size = max(1, round((right - x) * s)), max(1, round((bottom - y) * s))
        method = cv2.INTER_AREA if s < 1 else cv2.INTER_NEAREST
        proposal = {"Before edges": r.coarse, "Before filter": r.unfiltered}.get(mode, r.proposal)
        layers = [
            cv2.resize(a[y:bottom, x:right], size, interpolation=method)
            for a in (r.rgba, r.old, proposal, desk.draft)
        ]
        if mode == "Draft mask":
            return layers[3]
        return ui.composite(*layers, mode, desk.tint.get())

    def check(self, desk=None):
        desk = desk or self.desk
        desk.draw()
        np.testing.assert_array_equal(desk.photo, self.expected(desk))

    def test_every_mode_tint_and_scale(self):
        for scale in (0.3, 0.77, 0.999, 1, 1.0001, 1.25, 3.7, 8, 32):
            self.desk.scale = scale
            for center in ((45, 30), (0.4, 59.7)):  # Middle and a sheet corner.
                self.desk.center(*center)
                for mode in MODES:
                    for tint in TINTS:
                        with self.subTest(scale=scale, center=center, mode=mode, tint=tint):
                            self.desk.mode.set(mode)
                            self.desk.tint.set(tint)
                            self.check()

    def test_strips_cover_tall_and_wide_views(self):
        with patch.object(ui, "STRIP_PIXELS", 256):
            for shape in ((1, 1), (1, 700), (700, 1), (37, 100)):
                desk = self.make_desk(self.review(*shape), 900, 900)
                desk.mode.set("Difference")
                for desk.scale in (0.9, 1):
                    with self.subTest(shape=shape, scale=desk.scale):
                        desk.center(shape[1] / 2, shape[0] / 2)
                        self.check(desk)

    def test_edits_and_undo_show_at_an_unchanged_view(self):
        desk = self.desk
        for desk.scale in (0.5, 4):
            desk.center(45, 30)
            for mode in ("Draft", "Draft mask"):
                with self.subTest(scale=desk.scale, mode=mode):
                    desk.mode.set("Prediction")
                    self.check()
                    desk.mode.set(mode)
                    self.check()
                    before = desk.photo
                    desk.tool.set("Erase")
                    desk.press(SimpleNamespace(x=100, y=75, num=1))
                    desk.drag(SimpleNamespace(x=110, y=80, num=1))
                    self.assertFalse(np.array_equal(desk.photo, before))
                    self.check()
                    desk.undo()
                    desk.mode.set(mode)
                    self.check()
                    np.testing.assert_array_equal(desk.photo, before)

    def test_new_result_replaces_shrunk_layers_at_the_same_view(self):
        for _ in range(3):
            self.desk.open(self.review(300, 400))  # Opening fits the sheet, so the view repeats.
            self.assertLess(self.desk.scale, 1)
            for mode in MODES:
                with self.subTest(mode=mode):
                    self.desk.mode.set(mode)
                    self.check()
        # Nothing keeps an earlier result's full-size layers alive.
        self.assertEqual(len(self.desk.shrunk), 5)

    def test_zoom_that_keeps_origin_and_size_is_a_new_view(self):
        # Small scale changes can round to the same displayed size from different source crops.
        desk = self.make_desk(self.review(200, 200), 19, 19)
        desk.mode.set("Prediction")
        sizes = []
        for desk.scale in (0.5, 0.49, 0.48, 0.47, 0.46, 0.45, 0.4):
            desk.left = desk.top = 0
            self.check(desk)
            sizes.append(desk.photo.shape)
        self.assertLess(len(set(sizes)), len(sizes))

    def test_save_releases_the_result(self):
        desk = self.desk
        desk.scale = 0.5
        desk.center(45, 30)
        self.assertTrue(desk.shrunk)
        desk.root = Mock()
        with (
            patch.object(ui.messagebox, "askyesno", return_value=True),
            patch.object(ui, "approve", return_value=Path("review")),
        ):
            desk.save()
        self.assertIsNone(desk.result)
        self.assertEqual(desk.shrunk, [])


if __name__ == "__main__":
    unittest.main()

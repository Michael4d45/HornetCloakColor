"""Scene-independent cloak shader previews and per-sprite visual checks."""

import cv2
import numpy as np
from feedback import islands
from PIL import Image, ImageDraw

# Saturation and value multipliers for the four hex picks at the game's
# default boost (ColorMath.cs). Cyan retains the historical diagnostic preset.
CHECKS = ("White", "Black", "Green", "Blue")
PRESETS = {
    "White": (0, 1.38, None),
    "Black": (0, 0.18, None),
    "Green": (1, 1.38, 1),
    "Blue": (1, 1.38, 2),
    "Cyan": (1.8, 1, (1, 2)),
}


UNMIX_SAT = np.float32(0.44)


def tint_delta(rgba, color="Cyan"):
    """Full-weight change to premultiplied RGB before scene lighting."""
    sat, brightness, high = PRESETS[color]
    rgb = rgba[:, :, :3].astype(np.float32)
    value = rgb.max(axis=2)
    low_rgb = rgb.min(axis=2)
    overlay = np.maximum(0, value - (value - low_rgb) / UNMIX_SAT)
    cloak_v = np.maximum(0, value - overlay)
    cloak_min = np.maximum(0, low_rgb - overlay)
    peak = np.minimum(255, cloak_v * brightness)
    if sat:
        low = np.maximum(0, cloak_v - sat * (cloak_v - cloak_min))
        if brightness != 1:
            low *= peak / np.maximum(cloak_v, 1e-6)
        shifted = np.repeat(low[:, :, None], 3, axis=2)
        if isinstance(high, tuple):
            shifted[:, :, high] = peak[:, :, None]
        else:
            shifted[:, :, high] = peak
    else:
        shifted = peak[:, :, None]
    recolored = np.minimum(255, shifted + overlay[:, :, None])
    return (recolored - rgb) * (rgba[:, :, 3:4] / np.float32(255))


def over_backdrop(rgba):
    alpha = rgba[:, :, 3:4] / np.float32(255)
    return rgba[:, :, :3] * alpha + 31 * (1 - alpha)


def render(rgba, mask, color):
    rgb = over_backdrop(rgba)
    if mask is not None:
        rgb += tint_delta(rgba, color) * (mask[:, :, None] / np.float32(255))
    return np.rint(np.clip(rgb, 0, 255)).astype(np.uint8)


def peak_changes(pixels):
    """Largest absolute tint_delta channel for each check, computed one channel at a time."""
    *rgb, alpha = pixels.T.astype(np.float32, order="C")
    value = np.maximum.reduce(rgb)
    low_rgb = np.minimum.reduce(rgb)
    overlay = np.maximum(0, value - (value - low_rgb) / UNMIX_SAT)
    cloak_v = np.maximum(0, value - overlay)
    cloak_min = np.maximum(0, low_rgb - overlay)
    alpha /= 255
    for color in CHECKS:
        sat, brightness, high = PRESETS[color]
        peak = np.minimum(255, cloak_v * brightness)
        top = rest = np.minimum(255, peak + overlay)
        if sat:
            low = np.maximum(0, cloak_v - sat * (cloak_v - cloak_min))
            if brightness != 1:
                low *= peak / np.maximum(cloak_v, 1e-6)
            rest = np.minimum(255, low + overlay)
        change = [abs((top if k == high else rest) - channel) for k, channel in enumerate(rgb)]
        yield np.maximum.reduce(change) * alpha


def impacts(pixels, weights):
    """One maximum channel change per color and pixel, in 8-bit RGB units."""
    peaks = np.empty((len(CHECKS), len(pixels)), np.float32)
    # Short runs keep the temporaries in the CPU cache.
    for start in range(0, len(pixels), 16384):
        part = np.s_[start : start + 16384]
        for row, change in zip(peaks, peak_changes(pixels[part])):
            row[part] = change
    return {color: row * weights / 255 for color, row in zip(CHECKS, peaks)}


def rank(rgba, old, proposal):
    """Rank islands by the strongest local change, keeping tiny errors visible."""
    rows = []
    for roi, island, area in islands(rgba):
        new = proposal[roi]
        if old is None:
            # Prioritize partial predictions, still show confident selections.
            difference = np.minimum(new, 255 - new) + new // 8
        else:
            difference = cv2.absdiff(new, old[roi])
        y, x = np.nonzero(island & (difference > 0))
        if not len(y):
            continue
        field = np.zeros(island.shape, np.float32)
        scores = dict.fromkeys(CHECKS, 0.0)
        for start in range(0, len(y), 65536):
            sl = slice(start, start + 65536)
            idx = y[sl], x[sl]
            values = impacts(rgba[roi][idx], difference[idx])
            for color, v in values.items():
                scores[color] += float(v.sum())
            field[idx] = np.maximum.reduce(list(values.values()))
        if not field.any():
            continue
        # A localized fringe should still surface on a large sprite.
        local = cv2.boxFilter(field, -1, (25, 25), normalize=False, borderType=cv2.BORDER_CONSTANT)
        _, score, _, (cx, cy) = cv2.minMaxLoc(local)
        sy, sx = roi
        rows.append(
            {
                "box": [int(sx.start), int(sy.start), int(sx.stop), int(sy.stop)],
                "center": [int(cx + sx.start), int(cy + sy.start)],
                "score": score,
                "mean": {name: total / area for name, total in scores.items()},
                "color": max(scores, key=scores.get),
            }
        )
    return sorted(rows, key=lambda row: -row["score"])


def sheet(entries, *, reference="Saved", side=126):
    """Each entry is a label plus an isolated sprite, optional reference and prediction."""
    entries = list(entries)
    height = sum(26 + side * (1 + (old is not None)) for _, _, old, _ in entries)
    page = Image.new("RGB", (74 + 4 * side, max(54, height + 24)), "#15191e")
    draw = ImageDraw.Draw(page)
    for k, color in enumerate(CHECKS):
        draw.text((78 + side * k, 5), color, "white")
    if not entries:
        draw.text((8, 27), "No visible changes to review.", "white")
    top = 24
    for label, rgba, old, pred in entries:
        draw.text((6, top + 4), label, "#b5e5dc")
        top += 26
        for title, mask in ((reference, old), ("Prediction", pred)):
            if mask is None:
                continue
            draw.text((5, top + side // 2 - 5), title, "white")
            for k, color in enumerate(CHECKS):
                im = Image.fromarray(render(rgba, mask, color))
                scale = side / max(im.size)
                size = tuple(max(1, round(dim * scale)) for dim in im.size)
                im = im.resize(
                    size, Image.Resampling.NEAREST if scale >= 1 else Image.Resampling.LANCZOS
                )
                page.paste(
                    im, (74 + side * k + (side - im.width) // 2, top + (side - im.height) // 2)
                )
            top += side
    return page


def preview(result, rows, offset=0):
    targets = {tuple(row["box"]): k for k, row in enumerate(rows)}
    entries = {}
    if not rows:
        return sheet([])
    for roi, island, _ in islands(result.rgba):
        y, x = roi
        k = targets.get((x.start, y.start, x.stop, y.stop))
        if k is None:
            continue
        row = rows[k]
        # Bound the preview even for an opaque atlas with no separators.
        cx, cy = row["center"]
        crop = np.s_[
            max(0, cy - y.start - 192) : cy - y.start + 192,
            max(0, cx - x.start - 192) : cx - x.start + 192,
        ]
        a = result.rgba[roi][crop].copy()
        a[~island[crop]] = 0
        old = None if result.old is None else result.old[roi][crop]
        label = f"#{offset + k + 1}   ({cx}, {cy})    Strongest overall in {row['color'].lower()}"
        entries[k] = label, a, old, result.proposal[roi][crop]
    return sheet(entries[k] for k in sorted(entries))

"""Learn conservative ceilings from reviewed flat fades and vertical motion trails."""

import numpy as np
from feedback import islands


def classify(art, island):
    """Use only the sprite's artwork to identify a familiar fill or trail."""
    h, w = island.shape
    if island.size < 1000 or island.size > 1024**2:
        return None
    r, g, b, a = art[island].astype(np.int16).T
    if len(r) < 1000:
        return None
    pink = (r - g > 22) & (r - b > 10) & (g >= 100) & (a >= 240) & (b > g)
    if pink.sum() < 100:
        return None
    if (
        h >= 300
        and h > 3 * w
        and 0.2 < (g > 220).mean() < 0.75
        and 0.03 < (r < 48).mean() < 0.18
        and 0.3 < (a < 245).mean() < 0.7
    ):
        return "trail"
    if (r < 40).mean() > 0.1 or (g > 235).mean() < 0.03:
        return None
    colors, counts = np.unique(art[island][pink, :3], axis=0, return_counts=True)
    if counts.max() >= 60:
        return tuple(colors[counts.argmax()].tolist())
    return None


def trail_pixels(art, island):
    r, g, b = art[:, :, :3].astype(np.int16).transpose(2, 0, 1)
    pigment = r - g
    return pigment, island & (pigment > 3) & (pigment <= 40) & (r > b) & (g > 95)


def examples(art, island, previous, updated):
    """Store evidence by artwork so the caller can exclude a whole sheet."""
    style = classify(art, island)
    changed = island & (previous != updated)
    labels = updated[changed]
    if style is None or len(labels) < 100:
        return []
    if style == "trail":
        # Include unchanged highlights and opaque strokes as counterexamples.
        pigment, valid = trail_pixels(art, island)
        return [
            (0, 0, int(d), int(updated[valid & (pigment == d)].max()))
            for d in np.unique(pigment[valid])
            if (valid & (pigment == d)).sum() >= 4
        ]
    if 0 < labels[0] < 255 and np.all(labels == labels[0]) and np.all(previous[changed] > labels):
        return [(*style, int(labels[0]))]
    return []


def fit(samples):
    fills = {}
    trails = {}
    for sheet in samples:
        maxima = {}
        for r, g, b, value in sheet.tolist():
            if r == 0:
                maxima[b] = max(value, maxima.get(b, 0))
            else:
                fills.setdefault((r, g, b), set()).add(value)
        for pigment, value in maxima.items():
            trails.setdefault(pigment, []).append(value)
    limits = {k: next(iter(v)) for k, v in fills.items() if len(v) == 1}
    # Abstain outside the observed range. Leave room for quantization in
    # light, low-contrast motion streaks.
    curve = np.full(256, 255, np.uint8)
    for d, vals in trails.items():
        if len(vals) >= 2:
            curve[d] = min(255, max(vals) + 12)
    return limits, curve


def apply(rgba, proposal, samples, refine_motion):
    """Cap known flat fills. Return trail pixels needing a second vote."""
    points = []
    if not samples:
        return points
    limits, curve = fit(samples)
    motion = refine_motion and (curve < 255).any()
    if not limits and not motion:
        return points
    for roi, island, area in islands(rgba):
        if area < 1000:
            continue
        art = rgba[roi]
        style = classify(art, island)
        weights = proposal[roi]
        if style in limits:
            # Leave the dark seams, highlights and translucent rim alone.
            delta = np.abs(art[:, :, :3].astype(np.int16) - style)
            match = island & (delta.max(axis=2) <= 4) & (art[:, :, 3] >= 245)
            weights[match] = np.minimum(weights[match], min(255, limits[style] + 4))
        elif motion and style == "trail":
            pigment, valid = trail_pixels(art, island)
            y, x = np.nonzero(valid)
            cap = curve[pigment[y, x]]
            take = (weights[y, x] > cap) & (art[y, x, 1] >= 128)
            if take.any():
                points.append((y[take] + roi[0].start, x[take] + roi[1].start, cap[take]))
    return points


def combine(proposal, refit, points):
    for y, x, cap in points:
        proposal[y, x] = np.minimum(proposal[y, x], np.maximum(cap, refit[y, x]))

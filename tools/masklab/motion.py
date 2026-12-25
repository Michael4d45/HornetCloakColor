"""Refine moving red cloth within one visible sprite at a time."""

import cv2
import lightgbm as lgb
import numpy as np
from edges import smooth_fraction
from feedback import islands


def blurred(patch, island, *, training=False):
    """Look for broad, smooth pigment transitions around a dark fabric core."""
    r, g, b, a = patch[island].astype(np.int16).T
    red = (r - g > 8) & (r > b) & (b >= g - 3) & (r < 235)
    core = red & (r - g > 24) & (b > g + 2) & (b - g < 0.4 * (r - g)) & (a > 100)
    if (
        core.mean() < 0.04
        or (r < 150).mean() < 0.06
        or not 0.08 < (g > 220).mean() < 0.55
        or (a < 245).mean() < 0.25
    ):
        return False
    # Crisp poses have a uniform fill or a sharp red-to-black step. Count
    # moderately sloping pixels, so a thin antialias fringe alone won't qualify.
    # Keep nearby examples of crisp cloth crossing a soft slash in the
    # training pool. At inference the cloth itself must be blurred.
    fraction = smooth_fraction(patch, island, red if training else core)
    if training:
        return fraction > 0.32
    # A bright flash across otherwise black ink can be deliberately faded.
    # Don't force it up to normal fabric strength.
    mixed_flash = (r < 24).mean() > 0.20 and (r[core] > 165).mean() > 0.5
    # Sharp ink and a large flat-color fill are evidence against motion,
    # particularly when the adjacent weapon or effect is itself blurred.
    if mixed_flash or fraction <= 0.32:
        return False
    ink = ((r < 20) & (a > 200)).mean()
    flat = np.unique(patch[island][core], axis=0, return_counts=True)[1].max() / core.sum()
    return fraction * (1 - max(ink, flat)) > 0.32


def candidates(rgba, *, training=False):
    for roi, island, area in islands(rgba):
        if (
            1024 <= area
            and island.size <= 1024**2
            and blurred(rgba[roi], island, training=training)
        ):
            yield roi, island


def features(patch, island, y, x):
    """Measure cloth, white streaks and outlines across and along a smear."""
    r, g, b, alpha = cv2.split(np.where(island[:, :, None], patch, 0))
    red = cv2.subtract(r, g)
    excess = cv2.subtract(r, b)
    values = [c[y, x] for c in (r, g, b, alpha, red, excess, cv2.subtract(b, g))]
    for num, den in ((red, r), (excess, red)):
        values.append(np.rint(255.0 * num[y, x] / np.maximum(1.0, den[y, x])).clip(0, 255))
    # Premultiply neighborhood signals only. The target is a blend weight.
    planes = cv2.merge([red, r, g, alpha]).astype(np.float32)
    planes[:, :, :3] *= alpha[:, :, None] / np.float32(255)
    for length in (5, 15, 31):
        window = (length, length)
        means = cv2.blur(planes, window, borderType=cv2.BORDER_CONSTANT)[y, x]
        means[:, :3] *= 255 / np.maximum(1, means[:, 3:4])
        values.extend(np.rint(means).T)
        kernel = np.ones(window, np.uint8)
        for plane in (red, g, alpha):
            values.append(cv2.dilate(plane, kernel)[y, x])
        # Order-independent strongest and weakest directional support. A
        # thin highlight can have similar mean color to a broad blurred edge.
        line = np.eye(length, dtype=np.float32) / length
        along = np.stack(
            [
                cv2.filter2D(planes[:, :, 0], -1, k, borderType=cv2.BORDER_CONSTANT)[y, x]
                for k in (
                    line,
                    line[::-1],
                    np.ones((1, length), np.float32) / length,
                    np.ones((length, 1), np.float32) / length,
                )
            ]
        )
        values.extend([np.rint(along.min(axis=0)), np.rint(along.max(axis=0))])
    return np.column_stack(values).astype(np.uint8)


def sample(rgba, mask, seed):
    rng = np.random.default_rng(seed)
    rows = []
    for roi, island in candidates(rgba, training=True):
        y, x = np.nonzero(island)
        if len(y) > 8000:
            idx = rng.choice(len(y), 8000, replace=False)
            y, x = y[idx], x[idx]
        rows.append(np.column_stack([features(rgba[roi], island, y, x), mask[roi][y, x]]))
    return np.concatenate(rows) if rows else np.empty((0, 37), np.uint8)


def fit(samples, threads):
    if not samples:
        return None
    data = np.concatenate(samples)
    t = data[:, -1]
    if (t >= 192).sum() < 512 or (t == 0).sum() < 512 or ((t > 0) & (t < 255)).sum() < 64:
        return None
    train = lgb.Dataset(data[:, :-1].astype(np.float32), label=t / 255.0)
    return lgb.train(
        {
            "objective": "regression",
            "learning_rate": 0.08,
            "num_leaves": 24,
            "min_data_in_leaf": 30,
            "num_threads": threads,
            "verbosity": -1,
            "deterministic": True,
            "force_col_wise": True,
        },
        train,
        num_boost_round=80,
    )


def refine(model, rgba, proposal, threads):
    count = 0
    for roi, island in candidates(rgba):
        base = proposal[roi]
        if (base[island] >= 128).sum() < 64:
            continue
        patch = rgba[roi]
        r, g, b, _ = cv2.split(patch)
        support = cv2.dilate(base * island, np.ones((31, 31), np.uint8)) >= 64
        selected = (
            island
            & support
            & (cv2.subtract(r, g) > 3)
            & (r > b)
            & (cv2.subtract(g, b) <= 2)
            & (r < 228)
        )
        y, x = np.nonzero(selected)
        if not len(y):
            continue
        pred = model.predict(features(patch, island, y, x).astype(np.float32), num_threads=threads)
        predicted = 255 * np.clip((pred - 0.035) / 0.93, 0, 1)
        # Restore only missing support. Taper toward highlights, and avoid
        # lifting a faint pink fringe to full strength from a single vote.
        mix = 0.75 * np.clip((228.0 - r[y, x]) / 55, 0, 1)
        gain = np.rint(mix * np.maximum(0, predicted - base[y, x])).astype(np.uint8)
        # Avoid scattered changes when the edge model already covers the pose.
        if gain.sum() < 0.005 * base[island].sum():
            continue
        base[y, x] += gain
        count += 1
    return count

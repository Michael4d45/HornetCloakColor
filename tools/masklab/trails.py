"""Estimate partial cloak coverage where white streaks cross a motion trail."""

import coverage_update
import cv2
import lightgbm as lgb
import numpy as np
from feedback import islands

MIN_SHEETS = 3


def features(art, island):
    r, g, b, alpha = cv2.split(art.astype(np.float32))
    pigment = r - g
    valid = island & (pigment >= 4) & (pigment <= 55) & (g > 90) & (r > b)
    planes = [r, g, b, alpha, pigment, r - b, b - g]
    for size in (3, 5, 9):
        for field in (pigment, g, alpha):
            planes.append(cv2.blur(np.where(island, field, 0), (size, size)))
    return valid, np.column_stack([field[valid] for field in planes])


def samples(rgba):
    for roi, island, area in islands(rgba):
        if area >= 1000 and coverage_update.classify(rgba[roi], island) == "trail":
            valid, x = features(rgba[roi], island)
            if len(x):
                yield roi, valid, x


def train(rgba, mask, threads):
    """Train one vote per artwork. Never combine sheets before holdout."""
    rows = []
    for roi, valid, x in samples(rgba):
        weights = mask[roi][valid]
        if (
            np.count_nonzero((weights > 0) & (weights < 255)) >= 100
            and np.count_nonzero(weights < 32) >= 32
            and np.count_nonzero(weights > 192) >= 32
        ):
            rows.append((x, weights))
    if not rows:
        return None
    x, y = (np.concatenate(group) for group in zip(*rows))
    booster = lgb.train(
        {
            "objective": "regression",
            "learning_rate": 0.085,
            "num_leaves": 19,
            "min_data_in_leaf": 16,
            "num_threads": threads,
            "deterministic": True,
            "force_col_wise": True,
            "verbosity": -1,
        },
        lgb.Dataset(x, label=y),
        num_boost_round=95,
    )
    return booster.model_to_string()


def blend(weights, x, votes):
    """Move only toward the nearest end of the interval supported by all sheets."""
    if len(votes) < MIN_SHEETS:
        return weights
    low, high = np.min(votes, axis=0), np.max(votes, axis=0)
    delta = np.clip(weights, low, high) - weights
    green, alpha, pigment, red_blue, blue_green, mean = x[:, [1, 3, 4, 5, 6, 7]].T
    # Protect ink, neutral highlights and sharp crossings. At low alpha,
    # quantized RGB is particularly unreliable, so fade out the correction.
    soft = (green < 240) & (blue_green >= 0) & (red_blue >= 4) & (np.abs(mean - pigment) <= 4)
    support = np.clip((green - 96) / 32, 0, 1) * np.clip((alpha - 16) / 24, 0, 1)
    agreement = np.clip((60 - (high - low)) / 32, 0, 1)
    # Leave small differences alone, especially on opaque folds and dark seams.
    margin = 9 + 9 * np.clip((alpha - 128) / 127, 0, 1) + 16 * np.clip((160 - green) / 32, 0, 1)
    gain = 0.9 * np.clip((np.abs(delta) - margin) / 16, 0, 1)
    result = weights + delta * gain * soft * support * agreement
    return np.rint(result).clip(0, 255).astype(np.uint8)


def refine(rgba, proposal, models, threads):
    if len(models) < MIN_SHEETS:
        return
    predictors = []
    for roi, valid, x in samples(rgba):
        if not predictors:
            predictors = [lgb.Booster(model_str=text) for text in models]
        votes = [model.predict(x, num_threads=threads) for model in predictors]
        weights = proposal[roi]
        weights[valid] = blend(weights[valid], x, votes)

"""Detect cloak presence on connected islands of visible sprite pixels."""

from dataclasses import dataclass

import cv2
import lightgbm as lgb
import numpy as np

MIN_AREA = 64
REJECT_BELOW = 0.20

# The column order is part of the saved profile format. Detailed profiles append
# five (count, fraction) pairs, nine pigment percentiles and a flat-color fraction.
BASE_COLUMNS = 48
DETAILED_COLUMNS = BASE_COLUMNS + 10 + 9 + 1
WHITE_FRACTION = BASE_COLUMNS + 1
PIGMENT_FRACTION = BASE_COLUMNS + 3
PIGMENT_RED_MEDIAN = BASE_COLUMNS + 10 + 1
PIGMENT_RED_GREEN_P90 = BASE_COLUMNS + 10 + 5


def describe(pixels, area, width, height, *, detailed=False):
    r, g, b, a = pixels.astype(np.int32).T
    excess = r - np.maximum(g, b)
    warm = (r > g + 12) & (b > g + 2)
    dark = r < 160
    features = [area, min(width, height), max(width, height), area / (width * height)]
    for channel in (r, g, b, a, excess, r - g, b - g):
        features.extend(np.percentile(channel, (10, 50, 90, 99)))
    core = (excess > 25) & (a > 200) & dark
    for subset in (
        a > 240,
        r < 15,
        g > 220,
        warm,
        warm & dark,
        excess > 25,
        (excess > 15) & dark,
        core,
    ):
        features.extend([subset.sum(), subset.mean()])

    # A flash can wash out the fabric. Preserve flat warm fills and small dark red
    # cores even when the surrounding effect dominates the component's features.
    tint = (a > 200) & (excess > 12)
    colors = (r[tint] << 16) + (g[tint] << 8) + b[tint]
    flat = np.unique(colors, return_counts=True)[1].max(initial=0)
    protected = core.sum() >= 32 or flat >= 0.02 * area
    if detailed:
        # Separate costume colors from warm props. Strong red by itself also
        # describes drills, other characters and attack flashes.
        white = (np.minimum(np.minimum(r, g), b) >= 230) & (a > 180)
        pigment = tint & (b >= g + 3) & (r - g > 25)
        cloth = pigment & (r >= 62) & (r <= 145) & (r - g >= r * 0.38)
        for subset in (white, pigment, cloth, cloth & (b - g >= 15), tint & (g > b)):
            features.extend([subset.sum(), subset.mean()])
        if pigment.any():
            for channel in (r, r - g, b - g):
                features.extend(np.percentile(channel[pigment], (10, 50, 90)))
        else:
            features.extend([0] * 9)
        features.append(flat / area)
        # Preserve ambiguous flashes and small fragments. Let the classifier
        # veto large red objects even when the old warm-color guard fires.
        protected = protected and (white.mean() > 0.08 or area < 2048)
    return features, protected


@dataclass
class Regions:
    labels: np.ndarray
    ids: np.ndarray
    features: np.ndarray
    protected: np.ndarray

    def examples(self, mask):
        counts = np.bincount(self.labels[mask > 0], minlength=int(self.labels.max()) + 1)
        return np.column_stack((self.features, counts[self.ids] > 0))

    def rejected(self, scores):
        reject = (scores < REJECT_BELOW) & ~self.protected
        if self.features.shape[1] == DETAILED_COLUMNS:
            # Very saturated props (drills, barnacles) lack both a white head
            # and the usual muted red cloth. These are still recoverable.
            area, white, pigment, median_red, high_chroma = self.features[
                :, [0, WHITE_FRACTION, PIGMENT_FRACTION, PIGMENT_RED_MEDIAN, PIGMENT_RED_GREEN_P90]
            ].T
            reject |= (
                (area > 1500)
                & (white < 0.04)
                & (pigment > 0.07)
                & (high_chroma > 70)
                & (median_red < 144)
            )
        # Index by actual component ID. Bounding boxes can contain other sprites.
        lookup = np.zeros(int(self.labels.max()) + 1, bool)
        lookup[self.ids[reject]] = True
        return lookup[self.labels]


def sprite_at(rgba, x, y):
    """Find exactly the 8-connected island under the cursor, even for tiny fragments."""
    height, width = rgba.shape[:2]
    if not (0 <= x < width and 0 <= y < height and rgba[y, x, 3]):
        return None
    binary = (rgba[:, :, 3] > 0).astype(np.uint8)
    cv2.floodFill(binary, None, (x, y), 2, flags=8)
    return binary == 2


def segment(rgba, *, detailed=False):
    _, labels, boxes, _ = cv2.connectedComponentsWithStats((rgba[:, :, 3] > 0).astype(np.uint8))
    ids = np.flatnonzero(boxes[1:, 4] >= MIN_AREA) + 1
    rows, protected = [], []
    for i in ids:
        x, y, w, h, area = boxes[i]
        roi = np.s_[y : y + h, x : x + w]
        pixels = rgba[roi][labels[roi] == i]
        row, guard = describe(pixels, int(area), int(w), int(h), detailed=detailed)
        rows.append(row)
        protected.append(guard)
    features = np.asarray(rows, dtype=np.float32).reshape(
        len(ids), DETAILED_COLUMNS if detailed else BASE_COLUMNS
    )
    return Regions(labels, ids, features, np.asarray(protected, dtype=bool))


def detect(samples, rgba):
    """Fail open when a small profile has too few examples of either class."""
    # A sheet without transparent separators would be a single all-or-nothing decision.
    if not samples or rgba[:, :, 3].all():
        return None
    data = np.concatenate(samples)
    positives = np.count_nonzero(data[:, -1])
    if min(positives, len(data) - positives) < 10:
        return None
    regions = segment(rgba, detailed=data.shape[1] - 1 == DETAILED_COLUMNS)
    if not len(regions.ids):
        return None
    train = lgb.Dataset(data[:, :-1].copy(), label=data[:, -1].copy())
    model = lgb.train(
        {
            "objective": "binary",
            "num_threads": 3,
            "verbosity": -1,
            "num_leaves": 10,
            "min_data_in_leaf": 12,
            "deterministic": True,
            "force_col_wise": True,
            "learning_rate": 0.1,
        },
        train,
        num_boost_round=65,
    )
    scores = model.predict(regions.features, num_threads=3)
    return regions.rejected(scores)

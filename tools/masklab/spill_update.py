"""Guard a retrain after reviewing neutral specks and partial edge coverage."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import cv2
import numpy as np


def pack(prior, refit, target, samples, *, coverage=False):
    """Keep the original predictor intact, sharing any unchanged arrays with the refit."""
    with np.load(prior, allow_pickle=False) as old, np.load(refit, allow_pickle=False) as new:
        versions = (4, 6, 7) if coverage else (5,)
        if (
            int(old["version"]) not in versions
            or int(new["version"]) != 4
            or old["holdout"] != new["holdout"]
        ):
            raise ValueError("Incompatible previous profile or full refit.")
        before, after = (json.loads(str(z["records"])) for z in (old, new))
        if list(before) != list(after) or {k for k in before if before[k] != after[k]} != set(
            samples
        ):
            raise ValueError("Examples must cover exactly the changed training sheets.")
        data = {k: new[k] for k in new.files}
        replaceable = {"model", "edge_model", "motion_model", "records"}
        for key in samples:
            replaceable.update((key, "edges_" + key, "motion_" + key))
        for name in old.files:
            # The refit owns per-sheet trail models, including removed examples.
            if name.startswith("trail_"):
                continue
            if name not in data:
                data[name] = old[name]  # Previous ink examples and original predictors
            elif name != "version" and not np.array_equal(old[name], data[name]):
                if name not in replaceable:
                    raise ValueError("Unexpected changes to region or unrelated training samples.")
                # Keep the original predictor across successive refits.
                if "anchor_" + name not in old:
                    data["anchor_" + name] = old[name]
        for key, rows in samples.items():
            if coverage:
                data.pop("coverage_" + key, None)
                if len(rows):
                    data["coverage_" + key] = rows
            else:
                data["spill_" + key] = rows[:, [0, 1, 2, 3, -1]]
        data["version"] = 7 if coverage else 6
    target.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            np.savez_compressed(tmp, **data)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    try:
        tmp_path.replace(target)
    finally:
        tmp_path.unlink(missing_ok=True)


def candidates(rgba, proposal, rejected, examples):
    """Find isolated neutral specks supported by nearby reviewed colors from other sheets."""
    if not examples:
        return []
    training = np.vstack(examples).astype(np.int16)
    visible = rgba[:, :, 3] > 0
    covered = (proposal > 0) & visible
    if rejected is not None:
        covered &= ~rejected
    # Check whole connected marks. Never nibble at the rim of a larger mask.
    _, labels, stats, _ = cv2.connectedComponentsWithStats(covered.astype(np.uint8))
    points = []
    for label in np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] <= 3) + 1:
        left, top, width, height, _ = stats[label]
        y, x = np.nonzero(labels[top : top + height, left : left + width] == label)
        y += top
        x += left
        if proposal[y, x].max() > 16:
            continue
        patch = rgba[max(0, top - 2) : top + height + 2, max(0, left - 2) : left + width + 2]
        r, g, b, a = cv2.split(patch.astype(np.int16))
        if np.any((r > g + 7) & (r > b + 3) & (a > 6)):
            continue
        for color in rgba[y, x].astype(np.int16):
            r, g, b, a = color
            if a < 32 or r < 22 or r > b + 2:
                break
            distance = np.abs(training[:, :4] - color)
            near = training[(distance[:, :3].max(axis=1) <= 3) & (distance[:, 3] <= 16), 4]
            # A reviewed partial weight vetoes the entire mark.
            if len(near) < 2 or near.any():
                break
        else:
            points.append((y, x))
    return points


def combine(proposal, revised, points):
    """Only clear tiny remnants if both predictors give the entire mark little weight."""
    for y, x in points:
        if revised[y, x].max() <= 16:
            proposal[y, x] = 0

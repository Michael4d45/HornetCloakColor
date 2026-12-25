"""Local support for a retrain after a small batch of reviewed ink edits."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np


def signatures(patch, island, y, x):
    """Match the ink color and surrounding red/opacity distribution, ignoring direction."""
    # Pad with zero so a different sprite inside this bounding box never
    # contributes to a match. Include the center to avoid orientation bias.
    red = np.where(island, patch[:, :, 0], 0)
    alpha = np.where(island, patch[:, :, 3], 0)

    def neighborhood(plane):
        windows = np.lib.stride_tricks.sliding_window_view(np.pad(plane, 1), (3, 3))
        return np.sort(windows[y, x].reshape(len(y), 9), axis=1)

    return np.column_stack((patch[y, x], neighborhood(red), neighborhood(alpha)))


def examples(patch, island, previous, updated):
    changed = island & (previous != updated)
    y, x = np.nonzero(changed)
    return np.column_stack((signatures(patch, island, y, x), updated[y, x]))


def fit(samples):
    """Abstain when different training examples give the same edge competing labels."""
    targets = {}
    for rows in samples:
        for row in rows:
            key, label = row[:-1].tobytes(), int(row[-1])
            if targets.setdefault(key, label) != label:
                targets[key] = None
    return {key: v for key, v in targets.items() if v is not None}


def supported(patch, island, proposal, targets, style=None):
    """Only use the refit for partial coverage with direct local evidence."""
    if not targets:
        return
    y, x = np.nonzero(island & (proposal > 0) & (proposal < 255) & (patch[:, :, 0] < 32))
    for i, signature in enumerate(signatures(patch, island, y, x)):
        target = targets.get(signature.tobytes())
        # Similar dark lines can belong to a weapon. A positive ink review
        # is required to add coverage. Elsewhere only reduce existing spill.
        if target is None or target == proposal[y[i], x[i]]:
            continue
        # The same faint seam can be a fold or the outside of the cloak.
        # Without review, require two neighbors at least a quarter red.
        red = signature[4:13]
        if style in ("feather", "preserve") or (target < proposal[y[i], x[i]] and red[-2] >= 64):
            yield y[i], x[i], target


def combine(prior, refit, points):
    """Limit a refitted prediction to the interval supported by prior and examples."""
    for y, x, target in points:
        original = int(prior[y, x])
        prior[y, x] = np.clip(refit[y, x], min(original, target), max(original, target))


def save_npz(target, **data):
    """Atomically write a compressed .npz archive, cleaning up the temp file on failure."""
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


GUARD_KEY_PREFIXES = ("prior_", "anchor_", "ink_", "spill_", "coverage_")


def _has_guard_keys(names):
    return any(name.startswith(GUARD_KEY_PREFIXES) for name in names)


def load_pack_pair(
    prior,
    refit,
    samples,
    prior_versions,
    incompatible_msg,
    mismatch_msg,
    *,
    allow_guarded_prior=True,
):
    """Load and validate a (prior, refit) profile pair for guarded packing."""
    with np.load(prior, allow_pickle=False) as old, np.load(refit, allow_pickle=False) as new:
        if (
            int(old["version"]) not in prior_versions
            or int(new["version"]) != 7
            or (not allow_guarded_prior and _has_guard_keys(old.files))
            or _has_guard_keys(new.files)
            or old["holdout"] != new["holdout"]
        ):
            raise ValueError(incompatible_msg)
        before, after = (json.loads(str(z["records"])) for z in (old, new))
        if list(before) != list(after) or {k for k in before if before[k] != after[k]} != set(
            samples
        ):
            raise ValueError(mismatch_msg)
        return {k: old[k] for k in old.files}, {k: new[k] for k in new.files}, before


def pack(prior, refit, target, samples):
    """Keep both predictors and enough data to exclude a whole sheet from both."""
    old, data, before = load_pack_pair(
        prior,
        refit,
        samples,
        (7,),
        "An ink update requires two plain version 7 profiles.",
        "The ink examples must cover exactly the changed training sheets.",
        allow_guarded_prior=False,
    )
    if not np.array_equal(old["motion_model"], data["motion_model"]):
        raise ValueError("A motion model change requires a full rebuild.")
    for key in before:
        prefixes = (
            ("motion_", "regions_") if key in samples else ("motion_", "regions_", "", "edges_")
        )
        for prefix in prefixes:
            if not np.array_equal(old[prefix + key], data[prefix + key]):
                raise ValueError("Training samples changed outside the reviewed ink update.")
    for key in ["model", "edge_model", "records", *samples, *("edges_" + k for k in samples)]:
        data["prior_" + key] = old[key]
    for key, rows in samples.items():
        data["ink_" + key] = rows
    data["version"] = 7
    save_npz(target, **data)

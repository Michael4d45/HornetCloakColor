"""Learn soft red-channel cloak masks from exported sprite sheets."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import colors
import coverage_update
import cv2
import edges
import ink_update
import lightgbm as lgb
import motion
import numpy as np
import spill_update
import trails
from colors import tint_delta
from feedback import apply_feedback, decisions, identity, ink_decisions, islands
from holdout import Holdout
from PIL import Image
from regions import detect, segment
from sampling import choose

ROOT = Path(__file__).resolve().parents[2]
SHEETS = ROOT / "CloakMasks"
WORK = ROOT / ".masklab"
SUFFIX = "-original.png"
REVIEWED_EMPTY = frozenset(
    json.loads(Path(__file__).with_name("reviewed_empty.json").read_text(encoding="utf8")).values()
)
THREADS = 6
TILE = 128
cv2.setNumThreads(2)


def discover(folder=SHEETS):
    return sorted(folder.rglob("*" + SUFFIX))


def mask_path(source):
    if source.name.endswith(SUFFIX):
        return source.with_name(source.name[: -len(SUFFIX)] + ".png")
    return source.with_name(source.stem + "-mask.png")


def read_pair(source):
    with Image.open(source) as image:
        rgba = np.asarray(image.convert("RGBA"))
    path = mask_path(source)
    mask = None
    if path.exists():
        with Image.open(path) as image:
            if image.size != (rgba.shape[1], rgba.shape[0]):
                raise ValueError(f"Size mismatch between {source} and {path}")
            red = np.asarray(image.convert("RGB").getchannel("R"))
            # Only an explicit review of this exact artwork can label a blank template.
            if red.any() or fingerprint(rgba) in REVIEWED_EMPTY:
                mask = red
    return rgba, mask


def fingerprint(rgba):
    digest = sha256(str(rgba.shape).encode())
    digest.update(rgba)
    return digest.hexdigest()


def features(rgba, y, x):
    """Sample the same local context at training and inference time."""
    r, g, b, a = cv2.split(rgba)
    red = cv2.subtract(r, cv2.max(g, b))
    channels = [r, g, b, a, red, cv2.subtract(b, g), cv2.subtract(g, b)]
    values = [c[y, x] for c in channels]
    # Alpha-weighted context ignores the padding RGB of transparent sprites.
    premul = cv2.multiply(rgba, cv2.merge([a] * 4), scale=1 / 255)
    for size in (5, 17, 49):
        values.extend(cv2.blur(premul, (size, size))[y, x].T)
        values.append(cv2.blur(red, (size, size))[y, x])
    return np.column_stack(values)


def sample(rgba, mask, seed):
    visible = rgba[:, :, 3] > 0
    # Include edge pixels and red/pink negatives even on busy sheets.
    red = rgba[:, :, 0] > rgba[:, :, 1]
    groups = [
        (visible & (mask >= 128), 10000),
        (visible & (mask > 0) & (mask < 128), 1500),
        (visible & (mask == 0) & red, 10000),
        (visible & (mask == 0) & ~red, 10000),
    ]
    samples = [choose(group, limit, seed) for group, limit in groups]
    if not any(rows.size for rows in samples):
        raise ValueError("No visible pixels in training image")
    y, x = np.unravel_index(np.concatenate(samples), mask.shape)
    return np.column_stack([features(rgba, y, x), mask[y, x]])


def fit(samples):
    data = np.concatenate(samples)
    if data[:, -1].min() == data[:, -1].max():
        raise ValueError("Include visible examples of both cloak and background.")
    train = lgb.Dataset(data[:, :-1].astype(np.float32), label=data[:, -1] / 255.0)
    return lgb.train(
        {
            "objective": "regression",
            "num_threads": THREADS,
            "learning_rate": 0.11,
            "num_leaves": 40,
            "min_data_in_leaf": 25,
            "verbosity": -1,
            "deterministic": True,
            "force_col_wise": True,
        },
        train,
        num_boost_round=90,
    )


def profile_path(name, work=WORK):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 _-]{0,63}", name):
        raise ValueError("Use a short profile name with letters, numbers, spaces, _ or -.")
    return work / "profiles" / (name + ".npz")


def iter_training_sheets(sources, holdout, progress, label="Sampling"):
    """Load distinct, non-benchmark training sheets and reject conflicting duplicate labels."""
    seen = {}
    for i, source in enumerate(sources, 1):
        progress(f"{label} {i}/{len(sources)}   {source.parent.name}/{source.name}")
        rgba, mask = read_pair(source)
        if mask is None:
            progress(f"Skipped missing or unreviewed blank mask for {source.name}")
            continue
        key = fingerprint(rgba)
        if holdout.reserved(source, rgba, key):
            progress(f"Reserved for benchmark, skipping {source.parent.name}/{source.name}")
            continue
        mask_digest = sha256(mask).hexdigest()
        if key in seen:
            if seen[key]["mask"] != mask_digest:
                raise ValueError(
                    f"Identical artwork with conflicting masks. Select just one of "
                    f"{seen[key]['path']} and {source}."
                )
            continue
        seen[key] = {"path": str(source.resolve()), "mask": mask_digest}
        yield source, key, mask_digest, rgba, mask


def build(target, sources, progress=print):
    """Fit a scratch archive. Route writes to the live profile store through validation."""
    if target.parent.resolve() == (WORK / "profiles").resolve():
        from safety import train

        return train(target, sources, progress)
    holdout = Holdout()
    samples, records, regions, boundaries = {}, {}, {}, {}
    blurs = {}
    trail_models = {}
    for source, key, label, rgba, mask in iter_training_sheets(sources, holdout, progress):
        seed = int(key[:8], 16)
        samples[key] = sample(rgba, mask, seed)
        boundaries["edges_" + key] = edges.sample(rgba, mask, seed)
        blurs["motion_" + key] = motion.sample(rgba, mask, seed)
        trail = trails.train(rgba, mask, THREADS)
        if trail is not None:
            trail_models["trail_" + key] = trail
        regions["regions_" + key] = segment(rgba, detailed=True).examples(mask)
        records[key] = {"path": str(source.resolve()), "mask": label}
    if not samples:
        raise ValueError("Select a labelled, nonempty sheet outside the benchmark.")
    progress(f"Training on {len(samples)} distinct sheets…")
    model = fit(list(samples.values()))
    progress("Training the edge and transparency model…")
    expert = edges.fit(list(boundaries.values()), THREADS)
    progress("Training the motion blur model…")
    specialist = motion.fit(list(blurs.values()), THREADS)
    ink_update.save_npz(
        target,
        version=7,
        motion_model=specialist.model_to_string() if specialist is not None else "",
        **blurs,
        **trail_models,
        holdout=holdout.version,
        edge_model=expert.model_to_string() if expert is not None else "",
        **boundaries,
        records=json.dumps(records),
        model=model.model_to_string(),
        **samples,
        **regions,
    )
    return records


def training_paths(profile):
    with np.load(profile, allow_pickle=False) as saved:
        return [Path(record["path"]) for record in json.loads(str(saved["records"])).values()]


def pack_reviewed_ink(prior, refit, target, previous_masks):
    """Build a guarded profile from two ordinary fits and the backed-up mask tree."""
    _pack_reviewed(prior, refit, target, previous_masks, ink_update.pack)


def pack_reviewed_spill(prior, refit, target, previous_masks):
    """Add reviewed speck protection to a version 7 profile."""
    _pack_reviewed(prior, refit, target, previous_masks, spill_update.pack)


def pack_reviewed_coverage(prior, refit, target, previous_masks):
    """Refresh a guarded fit and learn ceilings for repeated fades and motion."""
    _pack_reviewed(prior, refit, target, previous_masks, spill_update.pack, coverage=True)


def _pack_reviewed(prior, refit, target, previous_masks, pack, *, coverage=False):
    if target.resolve() in (prior.resolve(), refit.resolve()):
        raise ValueError("Choose a separate output for the guarded profile.")
    with np.load(prior, allow_pickle=False) as old, np.load(refit, allow_pickle=False) as new:
        before, after = (json.loads(str(z["records"])) for z in (old, new))
    if list(before) != list(after):
        raise ValueError("Use the same training sheets in the same order.")
    samples = {}
    for key, record in after.items():
        if record == before[key]:
            continue
        source = Path(record["path"])
        rgba, updated = read_pair(source)
        with Image.open(previous_masks / mask_path(source).relative_to(SHEETS)) as image:
            previous = np.asarray(image.convert("RGB").getchannel("R"))
        if (
            fingerprint(rgba) != key
            or updated is None
            or previous.shape != updated.shape
            or sha256(previous).hexdigest() != before[key]["mask"]
            or sha256(updated).hexdigest() != record["mask"]
        ):
            raise ValueError(f"Artwork or masks do not match the two training runs for {source}.")
        changed = previous != updated
        rows = []
        count = 0
        for roi, island, _ in islands(rgba):
            n = np.count_nonzero(island & changed[roi])
            if n:
                count += n
                example = coverage_update.examples if coverage else ink_update.examples
                rows.extend(example(rgba[roi], island, previous[roi], updated[roi]))
        if not count or count != changed.sum():
            raise ValueError(f"Expected only visible corrections for {source}.")
        samples[key] = np.asarray(rows, dtype=np.uint8)
    if coverage:
        pack(prior, refit, target, samples, coverage=True)
    else:
        pack(prior, refit, target, samples)


def load_model(
    profile,
    rgba,
    progress,
    filter_regions,
    *,
    refine_edges=True,
    refine_motion=True,
    ink_targets=None,
    spill_samples=None,
    coverage_samples=None,
    trail_models=None,
    ink_refit=False,
):
    key = fingerprint(rgba)
    with np.load(profile, allow_pickle=False) as saved:
        version = int(saved["version"])
        if version != 7:
            raise ValueError("Rebuild this profile with the current version of Mask Lab.")
        records = json.loads(str(saved["records"]))
        training = [k for k in records if k != key]
        prior = ink_targets is not None
        anchor = prior or ink_refit
        if refine_edges and spill_samples is not None:
            spill_samples.extend(saved["spill_" + k] for k in training if "spill_" + k in saved)
        if refine_edges and coverage_samples is not None:
            coverage_samples.extend(
                saved["coverage_" + k] for k in training if "coverage_" + k in saved
            )
        if refine_edges and refine_motion and trail_models is not None:
            trail_models.extend(str(saved["trail_" + k]) for k in training if "trail_" + k in saved)
        if prior and refine_edges:
            ink_targets.update(
                ink_update.fit(saved["ink_" + k] for k in training if "ink_" + k in saved)
            )

        def weights(name):
            if prior and "prior_" + name in saved:
                return saved["prior_" + name]
            if anchor and "anchor_" + name in saved:
                return saved["anchor_" + name]
            return saved[name]

        regions = [saved["regions_" + k] for k in training] if filter_regions else []
        use_edges = refine_edges
        use_motion = use_edges and refine_motion
        if key not in records:
            text = str(weights("edge_model")) if use_edges else ""
            expert = lgb.Booster(model_str=text) if text else None
            blur_text = str(weights("motion_model")) if use_motion else ""
            specialist = lgb.Booster(model_str=blur_text) if blur_text else None
            return lgb.Booster(model_str=str(weights("model"))), False, regions, expert, specialist
        if len(records) == 1:
            raise ValueError(
                "This is the only training image. Add another sheet for independent review."
            )
        progress("Refitting without this sheet and its duplicates…")
        pixel = fit([weights(k) for k in training])
        expert = None
        if use_edges:
            progress("Refitting the edge model without this sheet…")
            expert = edges.fit([weights("edges_" + k) for k in training], THREADS)
        specialist = None
        if use_motion:
            progress("Refitting the motion blur model without this sheet…")
            specialist = motion.fit([weights("motion_" + k) for k in training], THREADS)
        return pixel, True, regions, expert, specialist


def predict(model, rgba, progress):
    h, w = rgba.shape[:2]
    result = np.zeros((h, w), np.uint8)
    # A halo around each block keeps the widest filter seamless.
    for top in range(0, h, 512):
        progress(f"Predicting   {top / h:.0%}")
        for left in range(0, w, 512):
            y, x = np.nonzero(rgba[top : top + 512, left : left + 512, 3])
            if not len(y):
                continue
            y += top
            x += left
            y0, x0 = max(0, top - 24), max(0, left - 24)
            patch = rgba[y0 : top + 536, x0 : left + 536]
            data = features(patch, y - y0, x - x0)
            weights = model.predict(data.astype(np.float32), num_threads=THREADS)
            # Suppress weak spill on background art, retaining a soft transition.
            result[y, x] = np.rint(np.clip((weights - 0.40) * (255 / 0.34), 0, 255)).astype(
                np.uint8
            )
    return result


def compare(old, proposal, visible):
    """Soft IoU preserves edge weights. Counts use a 50% threshold."""
    if old is None:
        return None
    union = np.maximum(old, proposal).sum(where=visible)
    intersection = np.minimum(old, proposal).sum(where=visible)
    return {
        "soft_iou": float(intersection / union) if union else 1.0,
        "added": int(np.count_nonzero(visible & (old < 128) & (proposal >= 128))),
        "removed": int(np.count_nonzero(visible & (old >= 128) & (proposal < 128))),
    }


def edge_errors(old, proposal, alpha):
    """Mean absolute difference in 8-bit mask units over three overlapping sets."""
    if old is None:
        return None
    visible = alpha > 0
    rim = (cv2.morphologyEx(old, cv2.MORPH_GRADIENT, np.ones((5, 5), np.uint8)) > 0) & visible
    delta = cv2.absdiff(old, proposal)
    regions = {
        "edge_mae": rim,
        "soft_mae": (old > 0) & (old < 255) & visible,
        "translucent_mae": rim & (alpha < 245),
    }
    return {key: float(delta[area].mean()) if area.any() else None for key, area in regions.items()}


def review_tiles(old, proposal, visible):
    # On new sheets prioritize intermediate weights, with a floor for confident hits.
    scores = (
        cv2.absdiff(old, proposal)
        if old is not None
        else cv2.add(np.minimum(proposal, 255 - proposal), proposal // 8)
    )
    scores[~visible] = 0
    return _rank_tiles(scores)


def _rank_tiles(scores):
    # Summing each strip first avoids a slow reduceat over the full atlas.
    columns = np.arange(0, scores.shape[1], TILE)
    sums = np.array(
        [
            np.add.reduceat(scores[top : top + TILE].sum(axis=0), columns)
            for top in range(0, len(scores), TILE)
        ]
    )
    return [
        (int(x) * TILE, int(y) * TILE)
        for y, x in sorted(zip(*np.nonzero(sums)), key=lambda p: sums[p], reverse=True)
    ]


def tint_tiles(rgba, old, proposal):
    """Prioritize visible recolor differences without allocating two rendered atlases."""
    if old is None:
        return None
    scores = cv2.absdiff(old, proposal)
    for top in range(0, len(scores), TILE):
        strip = scores[top : top + TILE]
        pixels = rgba[top : top + TILE]
        changed = strip > 0
        count = np.count_nonzero(changed)
        # Gathering changed pixels only pays off while they are a minority.
        if count > strip.size // 2:
            impact = np.abs(tint_delta(pixels)).max(axis=2)
            strip[:] = np.rint(strip * impact / 255)
        elif count:
            impact = np.abs(tint_delta(pixels[changed][None])[0]).max(axis=1)
            strip[changed] = np.rint(strip[changed] * impact / 255)
    return _rank_tiles(scores)


@dataclass
class Review:
    source: Path
    profile: str
    rgba: np.ndarray
    old: np.ndarray | None
    proposal: np.ndarray
    held_out: bool
    metrics: dict | None
    tiles: list
    unfiltered: np.ndarray | None = None
    baseline: dict | None = None
    filtered_tiles: list | None = None
    coarse: np.ndarray | None = None
    swirl_count: int = 0
    edge_tiles: list | None = None
    errors: dict | None = None
    reviewed_matches: int = 0
    flash_count: int = 0
    tint_tiles: list | None = None
    motion_count: int = 0
    motion_active: bool = False
    color_checks: list | None = None
    prediction_risks: list | None = None
    saved_risks: list | None = None


def _propose(profile, rgba, model, expert, specialist, known, progress, ink_targets=None):
    profile_name = profile.stem if isinstance(profile, Path) else str(profile)
    points = []
    proposal = predict(model, rgba, progress)
    coarse = None
    motion_count = 0
    matches = 0
    if expert is not None:
        styles = ink_decisions(known, profile_name)
        progress("Refining edges, flashes and swirls…")
        coarse = proposal
        proposal = edges.refine(expert, rgba, coarse, THREADS)
        edges.suppress_spill(rgba, proposal)
        edges.calibrate_fabric(rgba, proposal)
        if specialist is not None:
            progress("Recovering motion-blurred cloth…")
            motion_count = motion.refine(specialist, rgba, proposal, THREADS)
        for roi, island, area in islands(rgba):
            if area >= 1024 and island.size <= 1024**2:
                candidates = styles.get((*island.shape, area))
                style = candidates.get(identity(rgba[roi], island)) if candidates else None
                matches += int(style is not None)
                edges.refine_overlay(rgba[roi], island, proposal[roi])
                edges.refine_folds(rgba[roi], island, proposal[roi], ink_style=style)
                edges.recover_pink_folds(rgba[roi], island, proposal[roi])
                edges.refine_boundaries(rgba[roi], island, proposal[roi], ink_style=style)

                if ink_targets:
                    for y, x, target in ink_update.supported(
                        rgba[roi], island, proposal[roi], ink_targets, style
                    ):
                        points.append((roi[0].start + y, roi[1].start + x, target))
    return proposal, coarse, motion_count, matches, points


def profile_version(profile):
    if not Path(profile).is_file():
        return 0
    with np.load(profile, allow_pickle=False) as saved:
        return int(saved["version"])


def _residual_base_path(profile):
    """Extract embedded base archive once into a content-addressed cache under WORK."""
    with np.load(profile, allow_pickle=False) as saved:
        arch = json.loads(str(saved["arch"]))
        if not arch.get("residual", False) or "base_archive" not in saved:
            return None
        raw = bytes(saved["base_archive"].tobytes())
    digest = sha256(raw).hexdigest()[:16]
    cache = WORK / ".base-cache"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{profile.stem}-{digest}.npz"
    if not path.is_file():
        with NamedTemporaryFile(dir=cache, delete=False) as tmp:
            tmp.write(raw)
        Path(tmp.name).replace(path)
    return path


def review(
    profile,
    source,
    progress=print,
    *,
    filter_regions=True,
    refine_edges=True,
    refine_motion=True,
    use_decisions=True,
    pair=None,
    proposal_only=False,
):
    """Pass a loaded read_pair as pair. Use proposal_only to leave out scores and rankings."""
    return _review_core(
        profile,
        source,
        progress,
        filter_regions=filter_regions,
        refine_edges=refine_edges,
        refine_motion=refine_motion,
        use_decisions=use_decisions,
        pair=pair,
        proposal_only=proposal_only,
    )[0]


def _review_core(
    profile,
    source,
    progress=print,
    *,
    filter_regions=True,
    refine_edges=True,
    refine_motion=True,
    use_decisions=True,
    profile_name=None,
    pair=None,
    proposal_only=False,
):
    name = profile_name or Path(profile).stem
    rgba, old = pair or read_pair(source)
    visible = rgba[:, :, 3] > 0
    if profile_version(profile) == 8:
        import neural

        prior = None
        base_res = None
        rejected = None
        base_path = _residual_base_path(profile)
        if base_path is not None:
            base_res, rejected = _review_core(
                base_path,
                source,
                progress,
                filter_regions=filter_regions,
                refine_edges=refine_edges,
                refine_motion=refine_motion,
                use_decisions=use_decisions,
                profile_name=name,
                pair=(rgba, old),
                proposal_only=True,
            )
            prior = base_res.proposal
        proposal, held_out = neural.predict_profile(profile, rgba, progress, prior=prior)
        known = decisions() if filter_regions and use_decisions else {}
        if base_res is not None:
            base_rejected = rejected
            matches = base_res.reviewed_matches
            if known:
                # Re-run feedback on neural-only coverage (e.g., rectangle exclusions where the
                # base predicted nothing so base apply_feedback skipped the rectangle).
                neural_only = np.where(base_rejected, 0, proposal) if base_rejected is not None else proposal
                neural_rejected, extra_hits = apply_feedback(
                    rgba, neural_only, None, refine_edges=False, known=known
                )
                if neural_rejected is not None:
                    rejected = (
                        neural_rejected if rejected is None else (rejected | neural_rejected)
                    )
                    matches += extra_hits
            if base_rejected is not None and base_res.unfiltered is not None:
                base_only = base_rejected & (proposal == 0)
                proposal[base_only] = base_res.unfiltered[base_only]
            coarse = base_res.unfiltered if base_res.unfiltered is not None else prior
            swirl_count = base_res.swirl_count
            flash_count = base_res.flash_count
            motion_count = base_res.motion_count
            motion_active = base_res.motion_active
        else:
            matches = 0
            if known:
                rejected, matches = apply_feedback(
                    rgba, proposal, rejected, refine_edges=False, known=known
                )
            coarse = None
            swirl_count = flash_count = motion_count = 0
            motion_active = False
    else:
        ink_targets = {}
        spill_samples = []
        coverage_samples = []
        trail_models = []
        model, held_out, samples, expert, specialist = load_model(
            profile,
            rgba,
            progress,
            filter_regions,
            refine_edges=refine_edges,
            refine_motion=refine_motion,
            ink_targets=ink_targets,
            spill_samples=spill_samples,
            coverage_samples=coverage_samples,
            trail_models=trail_models,
        )
        progress("Checking separate sprites for cloaks…")
        rejected = detect(samples, rgba)
        # Also predict rejected pixels so a reviewer can inspect and restore them.
        known = decisions() if filter_regions and use_decisions else {}
        proposal, coarse, motion_count, matches, points = _propose(
            name, rgba, model, expert, specialist, known, progress, ink_targets
        )
        if points:
            progress("Checking retrained ink edges…")
            refit, _, _, edge, blur = load_model(
                profile,
                rgba,
                progress,
                False,
                refine_edges=refine_edges,
                refine_motion=refine_motion,
                ink_refit=True,
            )
            revised, *_ = _propose(name, rgba, refit, edge, blur, known, progress)
            ink_update.combine(proposal, revised, points)
        swirl_count = flash_count = 0
        if expert is not None:
            swirl_count, flash_count = edges.route_effects(rgba, proposal, rejected)
        if known:
            rejected, hits = apply_feedback(
                rgba, proposal, rejected, refine_edges=expert is not None, known=known
            )
            matches += hits
        specks = spill_update.candidates(rgba, proposal, rejected, spill_samples)
        trail_points = coverage_update.apply(rgba, proposal, coverage_samples, refine_motion)
        if specks or trail_points:
            progress("Checking tint against the retrained models…")
            refit, _, _, edge, blur = load_model(
                profile, rgba, progress, False, refine_motion=refine_motion
            )
            revised, *_ = _propose(name, rgba, refit, edge, blur, known, progress)
            spill_update.combine(proposal, revised, specks)
            coverage_update.combine(proposal, revised, trail_points)
        trails.refine(rgba, proposal, trail_models, THREADS)
        motion_active = expert is not None and specialist is not None

    if old is not None:
        # Restore padding only after inference. Labels must never seed predictions.
        proposal[~visible] = old[~visible]
        if coarse is not None:
            coarse[~visible] = old[~visible]
    unfiltered = None
    if rejected is not None:
        unfiltered = proposal.copy()
        proposal[rejected] = 0
    result = Review(
        source=source,
        profile=name,
        rgba=rgba,
        old=old,
        proposal=proposal,
        held_out=held_out,
        metrics=None,
        tiles=[],
        unfiltered=unfiltered,
        coarse=coarse,
        swirl_count=swirl_count,
        reviewed_matches=matches,
        flash_count=flash_count,
        motion_count=motion_count,
        motion_active=motion_active,
    )
    if proposal_only:
        return result, rejected
    result.metrics = compare(old, proposal, visible)
    result.tiles = review_tiles(old, proposal, visible)
    if unfiltered is not None:
        result.baseline = compare(old, unfiltered, visible)
        result.filtered_tiles = review_tiles(unfiltered, proposal, visible)
    if coarse is not None:
        refined = unfiltered if unfiltered is not None else proposal
        result.edge_tiles = review_tiles(coarse, refined, visible)
    result.errors = edge_errors(old, proposal, rgba[:, :, 3])
    result.tint_tiles = tint_tiles(rgba, old, proposal)
    result.color_checks = colors.rank(rgba, old, proposal)
    return result, rejected

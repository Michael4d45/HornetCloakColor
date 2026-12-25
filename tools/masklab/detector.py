"""Rank small mask regions for review, without needing a reference at inference."""

import json

import animation
import colors
import cv2
import ink_update
import lightgbm as lgb
import numpy as np
from animation_index import INDEX
from holdout import Holdout
from model import SHEETS, THREADS, WORK, discover, fingerprint, mask_path, read_pair
from PIL import Image

MODEL = WORK / "detector.npz"
VERSION = 3
SIDE = 32
HALO = 4
FOLDS = 5
# Signals summarized with visible-pixel densities and 3x3 neighbor context.
CONTEXT_IDX = (0, 2, 4, 5, 6, 7, 8, 14, 35, 37, 38, 39, 41, 44)


class IncompatibleDetectorError(ValueError):
    """Raised when detector.npz does not match the current detector or benchmark version."""


def grid(field):
    """Sum each tile, retaining right and bottom partial tiles."""
    y, x = (np.arange(0, n, SIDE) for n in field.shape)
    strip = np.add.reduceat(field, x, axis=1, dtype=np.float32)
    return np.add.reduceat(strip, y, axis=0).ravel()


def temporal(source, rgba, mask, index=INDEX, sheets=SHEETS):
    """Use only same-sheet clips so scanning never needs an adjacent sheet's labels."""
    if not index.is_file() or not source.resolve().is_relative_to(sheets.resolve()):
        return {}
    name = source.resolve().relative_to(sheets.resolve()).as_posix()
    clips, sizes = animation.read_clips(index)
    clips = [c for c in clips if all(f["sheet"] == name for f in c["frames"])]
    if not clips or (name in sizes and sizes[name] != list(rgba.shape[1::-1])):
        return {}
    images = {}
    for c in clips:
        for f in c["frames"]:
            k = animation.key(f)
            if k not in images:
                images[k] = animation.unpack(rgba, f), None, animation.unpack(mask, f)
    peaks = {}
    for c in animation.analyze(clips, images, lambda _: None):
        for t in c["transitions"]:
            match = t["prediction"]["match"]
            if match and match.get("point"):
                x, y = match["point"]
                key = (x // SIDE, y // SIDE)
                if key not in peaks or peaks[key][0] < match["score"]:
                    peaks[key] = match["score"], c["name"], t["start"], t["end"]
    return peaks


def features(art, mask, *, roi=None):
    """Each row describes one candidate region, never its target or coordinates."""
    r, g, b, a = cv2.split(art.astype(np.float32))
    visible = a > 0
    m = np.where(visible, mask, 0).astype(np.float32) / 255
    red = r - np.maximum(g, b)
    alpha = a / 255
    soft = (m > 0) & (m < 1)
    rim = cv2.morphologyEx(m, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    bright = np.maximum.reduce([r, g, b])
    low_rgb = np.minimum.reduce([r, g, b])
    overlay = np.maximum(0.0, bright - (bright - low_rgb) / float(colors.UNMIX_SAT))
    cloth = (red > 12) & (b >= g - 4)
    ink = bright < 32
    pink = (r > 160) & (b > g + 15)
    pale = (bright > 140) & (np.abs(red) < 24)
    missing = alpha * (1 - m) * cloth
    spill = alpha * m * (red <= 0)
    uncertainty = np.minimum(m, 1 - m)

    # Unmixed 4-color visual impact on visible pixels only (0..1)
    impact = np.zeros(m.shape, np.float32)
    vy, vx = np.nonzero(visible)
    if len(vy):
        ones = np.full(len(vy), 255, np.uint8)
        vals = colors.impacts(art[vy, vx], ones)
        impact[vy, vx] = np.maximum.reduce(list(vals.values())) * np.float32(1.0 / 255.0)

    # Spatial roughness inside soft zones (catches blocky/jagged transitions like 1424, 1776)
    blur3 = cv2.blur(m, (3, 3))
    rough = soft * np.abs(m - blur3)
    # Unmasked red cloth directly adjacent to already-masked cloak
    near_cloak = cv2.dilate((m > 0.1).astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    cloak_red = np.maximum(0.0, bright - overlay) * (red > 8) * (1.0 / 255.0)

    signals = [
        visible,
        alpha,
        m,
        m * alpha,
        uncertainty,
        missing,
        spill,
        m * pink,
        m * pale,
        soft * (a < 245),
        m * ink,
        cloth * soft,
        soft * ink,
        soft * pink,
        visible * rim,
        visible * (rim > 0.9),
        soft * rim,
        soft * (red <= 0),
        (m > 0) * (m < 0.1),
        (m > 0.9) & soft,
        cloth * alpha,
        m * (a < 128),
        alpha * (r - g),
        alpha * (b - g),
        alpha * bright,
        alpha * bright**2,
        m * red,
        alpha * pink,
        alpha * pale,
        visible * ink,
        (1 - m) * alpha * np.maximum(red, 0),
        m * np.maximum(-red, 0),
        m * (r > g) * (g > b + 5),
        m * (b > r),
        m * (a < 245) * ink,
        # Unmixed shader & spatial smoothness signals (indices 35..44)
        alpha * overlay * (1.0 / 255.0),
        m * alpha * overlay * (1.0 / 255.0),
        (1 - m) * alpha * cloak_red,
        rough,
        (1 - m) * impact,
        m * impact,
        uncertainty * impact,
        soft * (rim > 0.25),
        m * (overlay > 100) * (red < 25),
        (1 - m) * near_cloak * alpha * np.maximum(red, 0) * (1.0 / 255.0),
    ]
    return np.column_stack(
        [grid(field[roi] if roi is not None else field) for field in signals]
    )


def cost(art, mask, reference):
    """Review cost in approximate visible RGB units plus a small dark-ink term."""
    diff = cv2.absdiff(mask, reference)
    y, x = np.nonzero((art[:, :, 3] > 0) & (diff > 0))
    field = np.zeros(mask.shape, np.float32)
    if len(y):
        weights = diff[y, x]
        impacts = colors.impacts(art[y, x], weights)
        field[y, x] = np.maximum.reduce(list(impacts.values())) + weights / 32
    return grid(field)


def regions(source, rgba, mask, reference=None, *, index=INDEX, sheets=SHEETS):
    peaks = temporal(source, rgba, mask, index, sheets)
    h, w = mask.shape
    ny = (h + SIDE - 1) // SIDE
    nx = (w + SIDE - 1) // SIDE
    n_base = 45
    full = np.zeros((ny, nx, n_base), dtype=np.float32)
    loss_grid = np.zeros((ny, nx), dtype=np.float32) if reference is not None else None

    for top in range(0, h, 512):
        bottom = min(h, top + 512)
        if not rgba[top:bottom, :, 3].any():
            continue
        ty0 = top // SIDE
        for left in range(0, w, 512):
            right = min(w, left + 512)
            art = rgba[top:bottom, left:right]
            if not art[:, :, 3].any():
                continue
            tx0 = left // SIDE
            bh, bw = art.shape[:2]
            bny = (bh + SIDE - 1) // SIDE
            bnx = (bw + SIDE - 1) // SIDE
            # Include a spatial halo so 3x3 rim/blur and 7x7 dilate stay seamless across 512px boundaries.
            y0, y1 = max(0, top - HALO), min(h, bottom + HALO)
            x0, x1 = max(0, left - HALO), min(w, right + HALO)
            inner = np.s_[top - y0 : bottom - y0, left - x0 : right - x0]
            feat = features(
                rgba[y0:y1, x0:x1], mask[y0:y1, x0:x1], roi=inner
            ).reshape(bny, bnx, n_base)
            full[ty0 : ty0 + bny, tx0 : tx0 + bnx] = feat
            if reference is not None:
                loss_grid[ty0 : ty0 + bny, tx0 : tx0 + bnx] = cost(
                    art, mask[top:bottom, left:right], reference[top:bottom, left:right]
                ).reshape(bny, bnx)

    vis_y, vis_x = np.nonzero(full[:, :, 0] > 0)
    if not len(vis_y):
        return [], None, None, peaks

    # Build normalized visible densities (excluding index 0, which is identically 1.0) and 3x3 neighbor context.
    ctx = full[:, :, CONTEXT_IDX]
    vis_denom = np.maximum(full[:, :, 0:1], 1.0)
    dens = ctx[:, :, 1:] / vis_denom
    nbr_mean = cv2.boxFilter(ctx, -1, (3, 3), normalize=True, borderType=cv2.BORDER_CONSTANT)
    nbr_max = cv2.dilate(ctx, np.ones((3, 3), np.uint8), borderType=cv2.BORDER_CONSTANT)

    coords = list(zip(vis_x.tolist(), vis_y.tolist()))
    motion = np.array([peaks.get(k, (0,))[0] for k in coords], dtype=np.float32)[:, None]
    x = np.hstack(
        [
            full[vis_y, vis_x],
            dens[vis_y, vis_x],
            nbr_mean[vis_y, vis_x],
            nbr_max[vis_y, vis_x],
            motion,
        ]
    )
    losses = loss_grid[vis_y, vis_x] if reference is not None else None
    return coords, x, losses, peaks


def fit(x, y, weights=None, group_sizes=None):
    min_leaf = min(35, max(2, len(y) // 10))
    params = {
        "objective": "rank_xendcg",
        "learning_rate": 0.04,
        "num_leaves": 39,
        "min_data_in_leaf": min_leaf,
        "feature_fraction": 0.75,
        "bagging_fraction": 0.8,
        "bagging_freq": 1,
        "lambda_l2": 4.0,
        "num_threads": THREADS,
        "deterministic": True,
        "force_col_wise": True,
        "verbosity": -1,
    }
    # LightGBM caps query groups at 10,000 rows; split huge atlases into <=4,000-row groups.
    chunked = []
    for size in group_sizes or [len(y)]:
        for start in range(0, size, 4000):
            chunked.append(min(4000, size - start))
    rel = np.clip(np.rint(np.log1p(y) * 2.0), 0, 15).astype(np.int32)
    ds = lgb.Dataset(x, label=rel, group=chunked, weight=weights)
    return lgb.train(params, ds, num_boost_round=300)


def evaluate(scores, y):
    """How much historical correction cost would the first tenth of a queue cover?"""
    k = max(1, int(np.ceil(len(y) / 10)))
    top = np.argsort(-scores, kind="stable")[:k]
    return float(y[top].sum(dtype=np.float64))


def examples(before, proposals, sheets, index, progress):
    reserved = Holdout()
    seen = {}
    for source in discover(sheets):
        rgba, label = read_pair(source)
        if label is None:
            continue
        key = fingerprint(rgba)
        if reserved.reserved(source, rgba, key):
            continue
        if key in seen:
            if seen[key] != fingerprint(label):
                raise ValueError(f"Conflicting reviewed masks at {source}")
            continue
        seen[key] = fingerprint(label)
        used = set()
        for kind, roots, rel in [
            ("history", before, mask_path(source).relative_to(sheets)),
            ("proposal", proposals, source.relative_to(sheets)),
        ]:
            for root in roots:
                path = root / rel
                if not path.is_file():
                    continue
                with Image.open(path) as image:
                    earlier = np.asarray(image.convert("RGB").getchannel("R"))
                if earlier.shape != label.shape:
                    raise ValueError(f"Mask size changed at {path}")
                prior = fingerprint(earlier)
                if prior in used:
                    continue
                used.add(prior)
                progress(f"Learning from {path}")
                _, x, y, _ = regions(source, rgba, earlier, label, index=index, sheets=sheets)
                if x is not None:
                    yield key, kind, str(path), x, y


def train(before, proposals=(), *, target=MODEL, sheets=SHEETS, index=INDEX, progress=print):
    """Keep all versions of the same artwork in one fold, including renamed copies."""
    groups = list(examples(before, proposals, sheets, index, progress))
    keys = sorted({row[0] for row in groups})
    if len(keys) < FOLDS:
        raise ValueError(f"Need at least {FOLDS} distinct sheets with mask history.")
    assignments = {key: i % FOLDS for i, key in enumerate(keys)}
    models = {}
    rows = []
    for fold in range(FOLDS + 1):
        progress(f"Fitting error detector {fold + 1}/{FOLDS + 1}")
        training = [r for r in groups if assignments[r[0]] != fold]
        x = np.vstack([r[3] for r in training])
        y = np.concatenate([r[4] for r in training])
        if not y.any():
            raise ValueError("Not enough reviewed corrections across sheets.")
        # Most sheets have several saved revisions but only one independent
        # prediction. Keep prediction errors represented as history grows.
        weights = np.concatenate(
            [np.full(len(r[4]), 4.0 if r[1] == "proposal" else 1.0) for r in training]
        )
        group_sizes = [len(r[4]) for r in training]
        predictor = fit(x, y, weights, group_sizes=group_sizes)
        models[f"model_{fold}"] = predictor.model_to_string()
        for key, kind, path, features, losses in groups:
            if assignments[key] != fold:
                continue
            scores = predictor.predict(features, num_threads=THREADS)
            rows.append(
                {
                    "artwork": key,
                    "kind": kind,
                    "path": path,
                    "fold": fold,
                    "regions": len(losses),
                    "total": float(losses.sum(dtype=np.float64)),
                    "captured": evaluate(scores, losses),
                    "uncertainty": evaluate(features[:, 4], losses),
                }
            )
    report = {
        "sheets": len(keys),
        "folds": FOLDS,
        "regions": sum(r["regions"] for r in rows),
        "validation": {},
    }
    for kind in sorted({r["kind"] for r in rows}):
        group = [r for r in rows if r["kind"] == kind and r["total"]]
        if group:
            report["validation"][kind] = {
                k: float(np.mean([r[k] / r["total"] for r in group]))
                for k in ("captured", "uncertainty")
            }
    ink_update.save_npz(
        target,
        version=VERSION,
        holdout=Holdout().version,
        assignments=json.dumps(assignments),
        report=json.dumps(report),
        **models,
    )
    target.with_suffix(".json").write_text(
        json.dumps(dict(report, examples=rows), indent=2) + "\n", encoding="utf8"
    )
    return report


def rank(source, rgba, mask, *, target=None, index=INDEX, sheets=SHEETS):
    """Score the candidate alone. Reuse a validation model for known artwork."""
    if target is None:
        target = MODEL
    key = fingerprint(rgba)
    with np.load(target, allow_pickle=False) as archive:
        if (
            "version" not in archive
            or "holdout" not in archive
            or int(archive["version"]) != VERSION
            or str(archive["holdout"]) != Holdout().version
        ):
            raise IncompatibleDetectorError(
                "Retrain the error detector with the current benchmark."
            )
        assignments = json.loads(str(archive["assignments"]))
        fold = assignments.get(key, FOLDS)
        booster = lgb.Booster(model_str=str(archive[f"model_{fold}"]))
    coords, x, _, peaks = regions(source, rgba, mask, index=index, sheets=sheets)
    if x is None:
        return []
    scores = booster.predict(x, num_threads=THREADS)
    order = np.argsort(-scores, kind="stable")
    rows = []
    for idx in order:
        xy = coords[idx]
        features_ = x[idx]
        score = scores[idx]
        i, j = xy
        left, top = i * SIDE, j * SIDE
        cues = {
            "unmasked red": features_[5] + features_[37] * 2.0 + features_[44] * 2.0,
            "neutral or cool coverage": features_[6],
            "pink effect": features_[7],
            "pale edge": features_[8],
            "translucent edge": features_[9],
            "dark ink": features_[10],
            "rough soft transition": features_[38] * 4.0,
        }
        cue = max(cues, key=cues.get)
        if not cues[cue]:
            cue = "mask boundary"
        if xy in peaks and peaks[xy][0] >= animation.LOCAL_THRESHOLD:
            cue = "animation change"
        rows.append(
            {
                "box": [left, top, min(left + SIDE, mask.shape[1]), min(top + SIDE, mask.shape[0])],
                "score": round(float(score), 4),
                "cue": cue,
                "transition": peaks.get(xy),
            }
        )
    return rows


def inspect(result, progress=print):
    if MODEL.is_file():
        try:
            progress("Ranking prediction errors…")
            result.prediction_risks = rank(result.source, result.rgba, result.proposal)
            if result.old is not None:
                progress("Ranking saved mask errors…")
                result.saved_risks = rank(result.source, result.rgba, result.old)
                # Agreement is displayed separately and never enters the learner.
                changed = (result.proposal != result.old) & (result.rgba[:, :, 3] > 0)
                for queue in (result.saved_risks, result.prediction_risks):
                    for row in queue:
                        x, y, u, v = row["box"]
                        row["disagreement"] = int(changed[y:v, x:u].sum())
        except IncompatibleDetectorError as exc:
            result.prediction_risks = None
            result.saved_risks = None
            progress(f"Skipping error ranking: {exc}")
    return result


def agreement(row):
    if "disagreement" not in row:
        return "New sheet"
    if not row["disagreement"]:
        return "Masks agree"
    return f"{row['disagreement']} pixels differ"


def scan(profile, source, limit=24, *, work=WORK):
    """Write a read-only ranked report with zoomed views, including fully missed sprites."""
    from datetime import datetime

    from model import review
    from PIL import ImageDraw

    if limit < 1:
        raise ValueError("Choose a positive review limit.")
    if not MODEL.exists():
        raise ValueError("Run train-detector first.")
    result = inspect(review(profile, source))
    folder = work / "risks" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    report = {
        "source": str(source.resolve()),
        "profile": profile.stem,
        "artwork": fingerprint(result.rgba),
    }
    for layer, rows in (("prediction", result.prediction_risks), ("saved", result.saved_risks)):
        if rows is None:
            continue
        report[layer] = rows
        for start in range(0, min(len(rows), limit), 6):
            batch = rows[start : min(limit, start + 6)]
            page = Image.new("RGB", (644, len(batch) * 182), "#191d22")
            draw = ImageDraw.Draw(page)
            for n, item in enumerate(batch):
                x, y, right, bottom = item["box"]
                roi = np.s_[max(0, y - 16) : y + 48, max(0, x - 16) : x + 48]
                art = result.rgba[roi]
                title = f"#{start + n + 1}  {layer}  ({x}, {y})   {item['cue']}   score {item['score']:.1f}"
                draw.text((6, n * 182 + 2), title + "     " + agreement(item), "white")
                saved = None if result.old is None else result.old[roi]
                pred = result.proposal[roi]
                for col, (label, view) in enumerate(
                    [
                        ("Source", colors.render(art, None, "Green")),
                        ("Saved", None if saved is None else colors.render(art, saved, "Green")),
                        ("Prediction", colors.render(art, pred, "Green")),
                        ("Scored mask", pred if layer == "prediction" else saved),
                    ]
                ):
                    if view is None:
                        continue
                    left, top = col * 161 + 6, n * 182 + 35
                    draw.text((left, top - 17), label, "#bad2e0")
                    w, h = view.shape[1], view.shape[0]
                    page.paste(
                        Image.fromarray(view).resize((w * 2, h * 2), Image.Resampling.NEAREST),
                        (left, top),
                    )
                    x0, y0 = left + 2 * min(x, 16), top + 2 * min(y, 16)
                    draw.rectangle(
                        (x0, y0, x0 + 2 * (right - x) - 1, y0 + 2 * (bottom - y) - 1),
                        outline="#ffce65",
                    )
            page.save(folder / f"{layer}-{start // 6 + 1:03d}.png")
    path = folder / "risks.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    return path

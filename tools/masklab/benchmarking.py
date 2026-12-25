"""Score frozen, manually reviewed sprites with no saved review decisions."""

import json
from pathlib import Path

import colors
import cv2
import numpy as np
from feedback import identity, islands
from holdout import Holdout
from model import (
    SHEETS,
    WORK,
    compare,
    edge_errors,
    fingerprint,
    review,
    tint_delta,
)
from PIL import Image, ImageDraw


def reference(holdout, case, patch):
    """Ignore other sprites inside this bounding box, including disconnected centers."""
    for roi, island, area in islands(patch):
        if area == case["area"] and identity(patch[roi], island) == case["sprite"]:
            if island.shape != patch.shape[:2]:
                break
            with Image.open(holdout.folder / (case["name"] + ".png")) as image:
                mask = np.asarray(image.convert("L"))
            if (
                mask.shape != island.shape
                or fingerprint(mask) != case["mask"]
                or mask[~island].any()
            ):
                raise ValueError(f"Changed benchmark mask for {case['name']}")
            return mask, island
    raise ValueError(f"Changed benchmark sprite for {case['name']}")


def measure(patch, island, expected, predicted):
    """Score in mask units and in the preview's premultiplied RGB units."""
    alpha = np.where(island, patch[:, :, 3], 0)
    predicted = np.where(island, predicted, 0)
    values = compare(expected, predicted, island)
    values.update(edge_errors(expected, predicted, alpha))
    # A perfect empty prediction must not increase average cloak overlap.
    if not expected.any():
        values["soft_iou"] = None
    impact = np.abs(tint_delta(patch)).max(axis=2) * cv2.absdiff(expected, predicted) / 255
    values["tint_mae"] = float(impact[island].mean())
    tests = colors.impacts(patch[island], cv2.absdiff(expected, predicted)[island])
    for color, errors in tests.items():
        values[color.lower() + "_mae"] = float(errors.mean())
    values["worst_color_mae"] = float(np.maximum.reduce(list(tests.values())).mean())
    values["peak_tint_error"] = float(impact.max())
    values["spill_weight_px"] = float(predicted[expected == 0].sum() / 255)
    return values


def summarize(rows):
    result = {}
    for name in (
        "soft_iou",
        "edge_mae",
        "soft_mae",
        "translucent_mae",
        "tint_mae",
        "worst_color_mae",
        *(c.lower() + "_mae" for c in colors.CHECKS),
    ):
        valid = [row[name] for row in rows if row[name] is not None]
        result[name] = float(np.mean(valid)) if valid else None
    negatives = [row for row in rows if row["soft_iou"] is None]
    result["negative_spill_px"] = sum(row["spill_weight_px"] for row in negatives)
    result["negative_cases"] = len(negatives)
    result["positive_cases"] = len(rows) - len(negatives)
    return result


def preview(patch, island, expected, predicted):
    """Compare reference and model tints before lighting, with an amplified error view."""
    alpha = np.where(island, patch[:, :, 3], 0)[:, :, None] / np.float32(255)
    original = patch[:, :, :3] * alpha + 31 * (1 - alpha)
    change = tint_delta(patch) * island[:, :, None] / 255
    target = original + change * expected[:, :, None]
    actual = original + change * predicted[:, :, None]
    error = np.abs(target - actual) * 4
    strip = np.hstack([original, target, actual, error])
    image = Image.fromarray(np.clip(np.rint(strip), 0, 255).astype(np.uint8))
    image.thumbnail((720, 180))
    return image


def save_previews(target, cases, images):
    order = sorted(cases, key=lambda name: -cases[name]["tint_mae"])
    sheet = Image.new("RGB", (736, 32 + 208 * len(order)), "#13161a")
    draw = ImageDraw.Draw(sheet)
    draw.text((8, 7), "Each row shows original, reference, prediction and RGB error x4.", "white")
    for index, name in enumerate(order):
        y = 32 + 208 * index
        image = images[name]
        label = f"{name}    Mean tint error {cases[name]['tint_mae']:.3f}"
        draw.text((8, y), label, "white")
        sheet.paste(image, ((sheet.width - image.width) // 2, y + 21))
    sheet.save(target)


def regressions(changes):
    return [
        name
        for name, delta in changes.items()
        if delta.get("soft_iou", 0) < 0
        or delta["tint_mae"] > 0
        or delta.get("worst_color_mae", 0) > 0
    ]


def guarded_build(target, sources, baseline, *, work=WORK, progress=print):
    """Use the same replacement checks for callers of the original API."""
    from safety import train

    return train(target, sources, progress, against=baseline, work=work)


def run(profile, *, against=None, work=WORK, sheets=SHEETS, progress=print, refine_motion=True):
    holdout = Holdout()
    with np.load(profile, allow_pickle=False) as archive:
        holdout.check_profile(archive)
    previous = None
    if against is not None:
        baseline = Path(against)
        previous = json.loads(baseline.read_text(encoding="utf8"))
        if previous["benchmark"] != holdout.version:
            raise ValueError("The comparison uses a different benchmark.")
    cases = {}
    images = {}
    views = {}
    for sheet in holdout.sheets:
        source = sheets / sheet["source"]
        progress(f"Scoring {source}")
        result = review(
            profile, source, lambda _: None, use_decisions=False, refine_motion=refine_motion
        )
        if result.held_out or fingerprint(result.rgba) != sheet["rgba"]:
            raise ValueError(f"Training overlap or changed benchmark artwork at {source}")
        for case in sheet["cases"]:
            x, y, right, bottom = case["box"]
            roi = np.s_[y:bottom, x:right]
            patch = result.rgba[roi]
            expected, island = reference(holdout, case, patch)
            cases[case["name"]] = measure(patch, island, expected, result.proposal[roi])
            isolated = patch.copy()
            isolated[~island] = 0
            views[case["name"]] = isolated, expected, result.proposal[roi].copy()
            images[case["name"]] = preview(patch, island, expected, result.proposal[roi])
    summary = summarize(cases.values())
    report = {
        "benchmark": holdout.version,
        "profile": profile.stem,
        "motion_enabled": result.motion_active,
        "summary": summary,
        "cases": cases,
    }
    if previous is not None:
        if cases.keys() != previous["cases"].keys():
            raise ValueError("Comparison is missing benchmark cases.")
        changes = {}
        missing_worst_color = False
        for name, current in cases.items():
            old = previous["cases"][name]
            if current.get("worst_color_mae") is not None and old.get("worst_color_mae") is None:
                missing_worst_color = True
            changes[name] = {
                k: v - old[k]
                for k, v in current.items()
                if v is not None and old.get(k) is not None
            }
        if missing_worst_color:
            progress(
                "Warning: baseline predates per-color MAE fields; worst_color_mae regression check skipped."
            )
        report["change_from"] = previous["profile"]
        report["changes"] = changes
        for name in regressions(changes):
            delta = changes[name]
            message = (
                f"Inspect {name}   Δ overlap {delta.get('soft_iou', 0):+.5f}"
                f"   Δ tint error {delta['tint_mae']:+.5f}"
            )
            if "worst_color_mae" in delta:
                message += f"   Δ worst color {delta['worst_color_mae']:+.5f}"
            progress(message)
    folder = work / "benchmarks"
    folder.mkdir(parents=True, exist_ok=True)
    stem = profile.stem if refine_motion else profile.stem + ".no-motion"
    target = folder / (stem + ".json")
    if previous is not None and target.resolve() == baseline.resolve():
        raise ValueError("Use a separate baseline file so the comparison cannot overwrite it.")
    target.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8")
    save_previews(target.with_suffix(".png"), cases, images)
    order = sorted(cases, key=lambda name: -cases[name]["worst_color_mae"])
    colors.sheet(
        (
            (f"{name}    Mean worst color error {cases[name]['worst_color_mae']:.3f}", *views[name])
            for name in order
        ),
        reference="Reference",
    ).save(folder / (stem + ".colors.png"))
    progress(json.dumps(summary, indent=2))
    return target

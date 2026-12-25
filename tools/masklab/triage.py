"""Prepare and apply explicit per-sprite decisions from a visual review."""

import json
from pathlib import Path
from tempfile import NamedTemporaryFile

import colors
import cv2
import numpy as np
from feedback import DECISIONS, INK_STYLES, decisions, identity, islands, selection
from holdout import Holdout
from model import WORK, Review, fingerprint, read_pair
from PIL import Image, ImageDraw
from review import approve, stage

SIDE = 192
PAGE = 6
INK_CHOICES = {f"ink-{style}": style for style in INK_STYLES}


def cases(rgba, old, proposal):
    for roi, island, area in islands(rgba):
        predicted = proposal[roi][island]
        saved = old[roi][island] if old is not None else np.zeros_like(predicted)
        diff = cv2.absdiff(saved.reshape(-1, 1), predicted.reshape(-1, 1)).ravel()
        if not diff.any():
            continue
        y, x = roi
        yield (
            {
                "box": [int(x.start), int(y.start), int(x.stop), int(y.stop)],
                "size": [*island.shape, area],
                "sprite": identity(rgba[roi], island),
                "empty": not bool(saved.any()),
                "change": int(diff.sum()),
                "translucent": int(diff[rgba[roi][:, :, 3][island] < 245].sum()),
            },
            roi,
            island,
        )


def draw_case(page, index, item, rgba, old, proposal, island):
    top = (index % PAGE) * (SIDE + 24)
    d = ImageDraw.Draw(page)
    for column, label in enumerate((f"#{index + 1}   Source", "Saved", "Proposed", "Difference")):
        d.text((column * SIDE + 5, top + 4), label, fill="#dbebf7")
    d.text((3 * SIDE + 68, top + 4), str(item["box"][:2]), fill="#acc1d4")
    alpha = rgba[:, :, 3:4].astype(np.float32) / 255
    rgb = rgba[:, :, :3] * alpha + 30 * (1 - alpha)

    def overlay(mask):
        weight = mask[:, :, None].astype(np.float32) / 255 * 0.78
        return rgb * (1 - weight) + [30, 230, 220] * weight

    base = old if old is not None else np.zeros_like(proposal)
    delta = (proposal.astype(np.float32) - base)[:, :, None] / 255
    diff = (
        rgb * 0.4 + np.maximum(delta, 0) * [20, 210, 190] + np.maximum(-delta, 0) * [255, 106, 40]
    )
    for i, view in enumerate([rgb, overlay(base), overlay(proposal), diff]):
        if i == 1 and old is None:
            d.text((SIDE + 48, top + SIDE // 2), "No saved mask")
            continue
        view[~island] = 30
        image = Image.fromarray(np.clip(view, 0, 255).astype(np.uint8))
        scale = SIDE / max(image.size)
        size = tuple(max(1, round(n * scale)) for n in image.size)
        image = image.resize(
            size, Image.Resampling.NEAREST if scale >= 1 else Image.Resampling.LANCZOS
        )
        page.paste(image, (SIDE * i + (SIDE - size[0]) // 2, top + 24 + (SIDE - size[1]) // 2))


def prepare(result, *, mode="all", limit=24, work=WORK):
    if limit < 1 or mode not in ("all", "empty", "translucent", "colors"):
        raise ValueError("Choose a positive limit and a review mode.")
    folder = stage(result, work=work)
    rows = list(cases(result.rgba, result.old, result.proposal))
    key = "translucent" if mode == "translucent" else "change"
    rows = [row for row in rows if row[0][key] and (mode != "empty" or row[0]["empty"])]
    rows.sort(key=lambda r: -r[0][key])
    if mode == "colors":
        checks = result.color_checks
        if checks is None:
            checks = colors.rank(result.rgba, result.old, result.proposal)
        by_box = {tuple(item["box"]): (item, roi, island) for item, roi, island in rows}
        rows = [by_box[tuple(row["box"])] for row in checks]
    selected = rows[:limit]
    items = []
    for index, (item, roi, island) in enumerate(selected):
        if index % PAGE == 0:
            page = Image.new(
                "RGB", (4 * SIDE, (SIDE + 24) * min(PAGE, len(selected) - index)), "#1e1e1e"
            )
        draw_case(
            page,
            index,
            item,
            result.rgba[roi],
            None if result.old is None else result.old[roi],
            result.proposal[roi],
            island,
        )
        items.append(dict(item, decision="pending", note=""))
        if (index + 1) % PAGE == 0 or index + 1 == len(selected):
            number = index // PAGE + 1
            page.save(folder / f"page-{number:03d}.png")
            if mode == "colors":
                start = (number - 1) * PAGE
                colors.preview(result, checks[start : index + 1], start).save(
                    folder / f"page-{number:03d}.colors.png"
                )
    manifest = {
        "source": str(result.source.resolve()),
        "profile": result.profile,
        "held_out": result.held_out,
        "artwork": fingerprint(result.rgba),
        "saved": fingerprint(result.old) if result.old is not None else None,
        "proposal": fingerprint(result.proposal),
        "mode": mode,
        "unfiltered": fingerprint(result.unfiltered) if result.unfiltered is not None else None,
        "total": len(rows),
        "items": items,
    }
    path = folder / "cases.json"
    path.write_text(json.dumps(manifest, indent=2), encoding="utf8")
    return path


def resolve(path, *, write=False, work=WORK, registry=DECISIONS):
    manifest = json.loads(path.read_text(encoding="utf8"))
    source = Path(manifest["source"])
    rgba, old = read_pair(source)
    with Image.open(path.parent / "prediction.png") as image:
        proposal = np.asarray(image.convert("L"))
    if (
        fingerprint(rgba) != manifest["artwork"]
        or (fingerprint(old) if old is not None else None) != manifest["saved"]
        or fingerprint(proposal) != manifest["proposal"]
    ):
        raise ValueError("Artwork, mask or prediction changed. Prepare a new review.")
    selected = {tuple(item["box"]): item for item in manifest["items"]}
    if len(selected) != len(manifest["items"]):
        raise ValueError("Duplicate case.")
    known = decisions(registry)
    updated = known.copy()
    draft = None if old is None else old.copy()
    accepted = set()
    retained = set()
    unfiltered = None
    rejected = set()
    styled = set()
    holdout = Holdout()
    for item, roi, island in cases(rgba, old, proposal):
        action = selected.pop(tuple(item["box"]), None)
        if action is None:
            continue
        if any(action[k] != v for k, v in item.items()):
            raise ValueError("Review case changed.")
        choice = action["decision"]
        if choice in ("pending", "defer", "keep"):
            continue
        if not action["note"].strip():
            raise ValueError("Give a reason for each applied decision.")
        key = item["sprite"]
        if choice in INK_CHOICES:
            if action.get("rect") is not None:
                raise ValueError("Reviewed ink applies to the whole connected sprite.")
            if key in updated and "ink" not in updated[key]:
                raise ValueError("Ink style conflicts with another reviewed decision.")
            if key in holdout.sprites.get(tuple(item["size"]), ()):
                raise ValueError("Cannot remember an ink style for a benchmark pose.")
            ink = updated.get(key, {}).get("ink", {}).copy()
            style = INK_CHOICES[choice]
            profile = manifest["profile"]
            if key in styled and ink[profile]["style"] != style:
                raise ValueError("Conflicting ink styles for identical artwork.")
            ink[profile] = {"style": style, "reason": action["note"]}
            styled.add(key)
            updated[key] = {
                "size": item["size"],
                "source": source.parent.name + "/" + source.name,
                "box": item["box"],
                "ink": ink,
            }
        elif choice == "exclude":
            existing = updated.get(key)
            if existing is not None:
                if "ink" in existing:
                    raise ValueError("Exclusion conflicts with a reviewed ink style.")
                if existing.get("retain") or existing.get("stroke"):
                    raise ValueError("Exclusion conflicts with another reviewed decision.")
            rect = action.get("rect")
            region = selection(island, rect)
            if old is not None and old[roi][region].any():
                raise ValueError("Exclusion would cover a saved mask pixel.")
            if not proposal[roi][region].any():
                raise ValueError("Exclusion has no predicted pixels.")
            if existing is not None and existing.get("rect") != rect:
                raise ValueError("Conflicting exclusions for the same sprite.")
            rejected.add(key)
            updated[key] = {
                "size": item["size"],
                "source": source.parent.name + "/" + source.name,
                "box": item["box"],
                "reason": action["note"],
            }
            if rect is not None:
                updated[key]["rect"] = rect
        elif choice == "retain" and old is not None and manifest.get("unfiltered"):
            existing = updated.get(key)
            if existing is not None:
                if "ink" in existing:
                    raise ValueError("Retention conflicts with a reviewed ink style.")
                if not existing.get("retain"):
                    raise ValueError("Retention conflicts with another reviewed decision.")
            if unfiltered is None:
                with Image.open(path.parent / "unfiltered.png") as image:
                    unfiltered = np.asarray(image.convert("L"))
                if fingerprint(unfiltered) != manifest["unfiltered"]:
                    raise ValueError("Unfiltered prediction changed.")
            lost = island & (unfiltered[roi] > proposal[roi]) & (old[roi] > 0)
            if not lost.any():
                raise ValueError("No saved cloth suppressed by the filter.")
            retained.add(key)
            updated[key] = {
                "size": item["size"],
                "source": source.parent.name + "/" + source.name,
                "box": item["box"],
                "reason": action["note"],
                "retain": True,
            }
        elif choice in ("accept", "extend") and old is not None:
            accepted.add(key)
            values = proposal[roi][island]
            if choice == "extend":
                values = np.maximum(values, old[roi][island])
            draft[roi][island] = values
        else:
            raise ValueError("Only empty sprites can be excluded. Approve new sheets in the desk.")
    if selected or rejected & accepted or retained & (accepted | rejected):
        raise ValueError("Unknown or conflicting cases.")
    if styled & (accepted | rejected | retained):
        raise ValueError("Conflicting decisions for identical artwork.")
    for key in accepted:
        if "ink" not in updated.get(key, {}):
            updated.pop(key, None)
    changed = int(np.count_nonzero(draft != old)) if old is not None else 0
    report = {
        "changed_pixels": changed,
        "excluded": len(rejected),
        "retained": len(retained),
        "ink_styles": len(styled),
        "write": write,
    }
    if write:
        if changed:
            result = Review(
                source, manifest["profile"], rgba, old, proposal, manifest["held_out"], None, []
            )
            report["backup"] = str(approve(result, draft, work))
        if known != updated:
            with NamedTemporaryFile(
                mode="w", dir=registry.parent, delete=False, encoding="utf8"
            ) as f:
                # Keep each reviewed decision together in version control.
                entries = [
                    json.dumps(k) + ": " + json.dumps(v, sort_keys=True)
                    for k, v in sorted(updated.items())
                ]
                f.write("{\n  " + ",\n  ".join(entries) + "\n}\n")
            Path(f.name).replace(registry)
        (path.parent / "receipt.json").write_text(
            json.dumps(dict(report, review=manifest), indent=2), encoding="utf8"
        )
    return report

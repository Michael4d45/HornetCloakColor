"""Review operations shared by the desktop tool and batch predictions."""

import json
import shutil
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

import colors
import numpy as np
from model import TILE, WORK, Review, mask_path, read_pair, review_tiles
from PIL import Image, ImageDraw


def comparison_preview(result: Review):
    """Show representative crops for headless inspection, including lost matches."""
    picks = []
    if result.edge_tiles:
        picks.append(("Edges", result.edge_tiles[0]))
    if result.filtered_tiles:
        picks.append(("Filtered", result.filtered_tiles[0]))
        if result.old is not None:
            lost = np.minimum(result.old, result.unfiltered - result.proposal)
            if lost.any():
                at_risk = review_tiles(np.zeros_like(lost), lost, result.rgba[:, :, 3] > 0)
                picks.append(("Check loss", at_risk[0]))
    if result.tiles:
        picks.append(("Review", result.tiles[0]))
    if not picks:
        picks.append(("Overview", (0, 0)))
    columns = [("Source", None)]
    if result.old is not None:
        columns.append(("Existing", result.old))
    if result.coarse is not None:
        columns.append(("Before edges", result.coarse))
    if result.unfiltered is not None:
        columns.append(("Before filter", result.unfiltered))
    columns.append(("Prediction", result.proposal))
    size = 2 * TILE
    output = Image.new("RGB", (len(columns) * size, len(picks) * (size + 24)), "#12151a")
    paint = ImageDraw.Draw(output)
    for row, (label, (x, y)) in enumerate(picks):
        left, top = max(0, x - TILE // 2), max(0, y - TILE // 2)
        roi = np.s_[top : top + size, left : left + size]
        if label == "Overview":
            roi = np.s_[:, :]
        src = Image.fromarray(result.rgba[roi])
        src.thumbnail((size, size))
        original = Image.new("RGB", src.size, "#202328")
        original.paste(src, mask=src.getchannel("A"))
        for col, (title, weights) in enumerate(columns):
            view = original.copy()
            if weights is not None:
                layer = Image.fromarray(weights[roi]).resize(src.size).point(lambda w: w * 0.78)
                view.paste("#28dddd", (0, 0, *src.size), layer)
            pos = col * size, row * (size + 24)
            text = f"{label}  ({x}, {y})" if not col else title
            paint.text((pos[0] + 6, pos[1] + 5), text, fill="white")
            output.paste(view, (pos[0], pos[1] + 24))
    return output


def stage(result: Review, draft=None, work=WORK):
    """Keep candidates, approved output and metadata outside the packaged tree."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = work / "reviews" / stamp
    folder.mkdir(parents=True)
    Image.fromarray(result.proposal).save(folder / "prediction.png")
    comparison_preview(result).save(folder / "comparison.png")
    if result.color_checks is not None:
        colors.preview(result, result.color_checks[:8]).save(folder / "colors.png")
    if result.unfiltered is not None:
        Image.fromarray(result.unfiltered).save(folder / "unfiltered.png")
    if result.coarse is not None:
        Image.fromarray(result.coarse).save(folder / "coarse.png")
    if draft is not None:
        Image.fromarray(draft).save(folder / "approved.png")
    report = {
        "source": str(result.source.resolve()),
        "profile": result.profile,
        "held_out": result.held_out,
        "comparison": result.metrics,
        "before_filter": result.baseline,
        "edge_errors": result.errors,
        "edge_model_active": result.coarse is not None,
        "swirl_count": result.swirl_count,
        "flash_count": result.flash_count,
        "motion_active": result.motion_active,
        "motion_sprites": result.motion_count,
        "color_ranking": "disagreement" if result.old is not None else "review_priority",
        "color_checks": result.color_checks,
        "reviewed_matches": result.reviewed_matches,
        "edge_tiles_xy": result.edge_tiles,
        "tint_tiles_xy": result.tint_tiles,
        "filtered_tiles_xy": result.filtered_tiles,
        "review_tiles_xy": result.tiles,
    }
    (folder / "review.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return folder


def approve(result: Review, draft, work=WORK):
    """Called only after confirmation. Reject stale previews and retain exact backups."""
    path = mask_path(result.source)
    source, old = read_pair(result.source)
    if not np.array_equal(source, result.rgba) or not np.array_equal(old, result.old):
        raise ValueError("Artwork or mask changed since prediction. Reopen the sheet first.")
    if draft.shape != source.shape[:2] or draft.dtype != np.uint8:
        raise ValueError("Expected a matching 8-bit mask.")
    folder = stage(result, draft, work)
    if path.exists():
        shutil.copy2(path, folder / "before.png")
    with NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        shutil.copyfile(folder / "approved.png", temp)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return folder

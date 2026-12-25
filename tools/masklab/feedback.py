"""Exact matches for reviewed sprite decisions, independent of atlas layout."""

import json
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np
from edges import apply_stroke

DECISIONS = Path(__file__).with_name("reviewed.json")
INK_STYLES = ("preserve", "outline", "feather")


def decisions(path=DECISIONS):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}


def islands(rgba):
    _, labels, boxes, _ = cv2.connectedComponentsWithStats((rgba[:, :, 3] > 0).astype(np.uint8))
    for k, (x, y, w, h, area) in enumerate(boxes[1:], 1):
        roi = np.s_[y : y + h, x : x + w]
        yield roi, labels[roi] == k, int(area)


def identity(patch, island):
    # Mask out other sprites inside the rectangle, including disconnected centers.
    isolated = np.zeros_like(patch)
    isolated[island] = patch[island]
    digest = sha256(str(isolated.shape).encode())
    digest.update(isolated)
    return digest.hexdigest()


def selection(island, rect):
    """Limit a reviewed exclusion to a local rectangle inside a merged sprite."""
    if rect is None:
        return island
    x, y, right, bottom = rect
    h, w = island.shape
    if not all(type(n) is int for n in rect) or not (0 <= x < right <= w and 0 <= y < bottom <= h):
        raise ValueError("Invalid sprite-relative exclusion rectangle.")
    result = np.zeros_like(island)
    result[y:bottom, x:right] = island[y:bottom, x:right]
    if not result.any():
        raise ValueError("No sprite pixels inside this rectangle.")
    return result


def ink_decisions(known, profile):
    """Index the reviewed edge styles by sprite size before hashing pixels."""
    styles = {}
    for key, record in known.items():
        entry = record.get("ink", {}).get(profile)
        if entry is None:
            continue
        if entry["style"] not in INK_STYLES:
            raise ValueError("Unknown reviewed ink style.")
        styles.setdefault(tuple(record["size"]), {})[key] = entry["style"]
    return styles


def apply_feedback(rgba, proposal, rejected, path=DECISIONS, *, refine_edges=True, known=None):
    if known is None:
        known = decisions(path)
    if not known:
        return rejected, 0
    sizes = {tuple(record["size"]) for record in known.values() if "ink" not in record}
    hits = 0
    for roi, island, area in islands(rgba):
        if (*island.shape, area) not in sizes:
            continue
        record = known.get(identity(rgba[roi], island))
        if record is None or "ink" in record:
            continue
        if record.get("stroke"):
            # A reviewed spin can be completely missing before the veto.
            # Recompute from the artwork, even on sheets without saved labels.
            if refine_edges:
                apply_stroke(rgba, proposal, rejected, roi, island)
                hits += 1
            continue
        selected = selection(island, record.get("rect"))
        if not proposal[roi][selected].any():
            continue
        keep = record.get("retain", False)
        if rejected is None:
            if keep:
                continue
            rejected = np.zeros(proposal.shape, dtype=bool)
        rejected[roi][selected] = not keep
        hits += 1
    return rejected, hits

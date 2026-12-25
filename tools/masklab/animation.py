"""Read-only temporal review of saved and predicted cloak masks."""

import base64
import json
from datetime import datetime
from pathlib import Path

import colors
import cv2
import numpy as np
from animation_index import INDEX
from model import SHEETS, WORK, read_pair, review

LAYERS = ("saved", "prediction")
LOCAL_THRESHOLD = 8


def key(frame):
    return frame["sheet"], tuple(frame.get("box", [])), frame.get("packed", False)


def unpack(image, frame):
    if image is None:
        return None
    if frame.get("blank"):
        return np.zeros((1, 1, *image.shape[2:]), image.dtype)
    x, y, u, v = frame["box"]
    if not (0 <= x < u <= image.shape[1] and 0 <= y < v <= image.shape[0]):
        raise ValueError(f"Frame outside sheet: {frame['name']}")
    crop = image[y:v, x:u]
    if frame.get("packed"):
        crop = crop.swapaxes(0, 1)[::-1, ::-1]
    return crop.copy()


def atlas_point(frame, x, y):
    left, top, right, bottom = frame["box"]
    if frame.get("packed"):
        return [int(right - 1 - y), int(bottom - 1 - x)]
    return [int(left + x), int(top + y)]


def read_clips(path, filters=()):
    data = json.loads(path.read_text(encoding="utf8"))
    clips = []
    for clip in data["clips"]:
        if filters and not any(f.casefold() in clip["name"].casefold() for f in filters):
            continue
        frames = clip["frames"]
        if len(frames) < 2 or not 0 < clip["fps"] <= 240:
            raise ValueError(f"Invalid length or frame rate for {clip['name']}")
        loop = clip.get("loop")
        if loop is not None and (type(loop) is not int or not 0 <= loop < len(frames)):
            raise ValueError(f"Invalid loop start for {clip['name']}")
        for f in frames:
            origin = f.setdefault("origin", [0, 0])
            box = f.get("box", [])
            if len(origin) != 2 or any(type(v) is not int or abs(v) > 8192 for v in origin):
                raise ValueError(f"Invalid frame origin in {clip['name']}")
            if not f.get("blank") and (len(box) != 4 or any(type(v) is not int for v in box)):
                raise ValueError(f"Invalid frame box in {clip['name']}")
        clips.append(clip)
    if not clips:
        raise ValueError("No matching clips.")
    return clips, data.get("sizes", {})


def load_frames(clips, sizes, profile, sheets, progress):
    groups = {}
    for c in clips:
        for f in c["frames"]:
            groups.setdefault(f["sheet"], {})[key(f)] = f
    images = {}
    for name, entries in groups.items():
        path = (sheets / name).resolve()
        if not path.is_relative_to(sheets.resolve()):
            raise ValueError(f"Expected a path under {sheets}")
        progress(f"Reading {name}")
        if profile:
            result = review(profile, path, progress)
            rgba, mask, pred = result.rgba, result.old, result.proposal
            del result
        else:
            rgba, mask = read_pair(path)
            pred = None
        if name in sizes and list(rgba.shape[1::-1]) != sizes[name]:
            raise ValueError(f"Sheet dimensions changed for {name}. Rebuild the clip index.")
        for k, f in entries.items():
            images[k] = tuple(unpack(im, f) for im in [rgba, mask, pred])
        del rgba, mask, pred  # Release full atlases before processing the next sheet.
    return images


def measures(rgba, mask):
    """Report independent visual cues. Red props can also carry pink pigment."""
    if mask is None:
        return None
    r, g, b, a = cv2.split(rgba.astype(np.float32))
    opacity = a / 255
    weight = mask / np.float32(255)
    pigment = np.maximum(0, np.minimum(r - g, r - b)) * (b >= g - 3) * opacity
    support = opacity * ((r - g > 18) & (r > b + 4) & (b >= g - 3) & (r > 35) & (r < 212))
    mass = opacity * weight
    return {
        "area": round(float(mass.sum()), 2),
        "coverage": round(float((weight * support).sum() / support.sum()), 5)
        if support.sum() >= 32
        else None,
        "pink": round(float(((1 - weight) * pigment).sum() / pigment.sum()), 5)
        if pigment.sum() >= 255
        else None,
        "soft": round(float((mass * ((mask > 0) & (mask < 255))).sum() / mass.sum()), 5)
        if mass.sum() > 1
        else None,
    }


def transitions(clip):
    """A one-shot replay reset is not a transition in the game."""
    n = len(clip["frames"])
    pairs = [(i, i + 1) for i in range(n - 1)]
    loop = clip.get("loop")
    if loop is not None and loop != n - 1:
        pairs.append((n - 1, loop))
    return pairs


def canvas(frames, images):
    x, y = np.array([f["origin"] for f in frames]).T
    w, h = np.array([images[key(f)][0].shape[1::-1] for f in frames]).T
    return [int(x.min()), int(y.min()), int((x + w).max() - x.min()), int((y + h).max() - y.min())]


def correspondence(first, second, origin1, origin2):
    """Match source artwork independently of the two mask layers."""
    if first is second or np.array_equal(first, second):
        y, x = np.nonzero(first[:, :, 3])
        return (y, x), (y, x), np.ones(len(y), np.float32)
    dx, dy = np.subtract(origin2, origin1)
    h, w = first.shape[:2]
    hh, ww = second.shape[:2]
    left, top = min(0, dx), min(0, dy)
    width, height = max(w, ww + dx) - left, max(h, hh + dy) - top
    if width * height > 2048**2:
        raise ValueError("Frame extents too large. Check the clip pivots.")

    def fields(src, x, y):
        out = np.zeros((height, width, 4), np.uint8)
        layer = out[y - top : y - top + len(src), x - left : x - left + src.shape[1]]
        layer[:] = src
        layer[:, :, :3] = np.rint(src[:, :, :3] * (src[:, :, 3:4] / np.float32(255)))
        # Ink on transparency and black ink on white both need contrast.
        gray = cv2.addWeighted(out[:, :, 0], 0.65, out[:, :, 3], 0.35, 0)
        return out, cv2.resize(
            gray, (max(1, width // 2), max(1, height // 2)), interpolation=cv2.INTER_AREA
        )

    a, gray1 = fields(first, 0, 0)
    b, gray2 = fields(second, dx, dy)
    # Estimate backward flow at half resolution. Also try the original
    # pivot-aligned point for static cloth near a moving limb.
    flow = cv2.calcOpticalFlowFarneback(gray2, gray1, None, 0.5, 3, 13, 3, 5, 1.1, 0)
    flow = cv2.resize(flow, (width, height)) * [width / gray1.shape[1], height / gray1.shape[0]]
    y, x = np.nonzero(b[:, :, 3])
    if not len(y):
        return None
    local_a = cv2.blur(a, (5, 5))
    local_b = cv2.blur(b, (5, 5))

    def distance(py, px):
        pixel = np.abs(a[py, px].astype(np.int16) - b[y, x]).max(axis=1)
        context = np.abs(local_a[py, px].astype(np.int16) - local_b[y, x]).max(axis=1)
        return pixel + context // 2

    u, v = np.rint(flow[y, x]).astype(int).T
    py, px = (y + v).clip(0, height - 1), (x + u).clip(0, width - 1)
    direct = distance(y, x)
    moved = distance(py, px)
    same = direct <= moved
    py[same] = y[same]
    px[same] = x[same]
    residual = np.minimum(direct, moved)
    valid = (residual < 24) & (a[py, px, 3] > 0)
    if not valid.any():
        return None
    return (
        (py[valid] + top, px[valid] + left),
        (y[valid] + top - dy, x[valid] + left - dx),
        np.minimum(1, (24 - residual[valid]) / 16).astype(np.float32),
    )


def pigment_confidence(first, second, prev, now):
    """Cross-check flicker on strokes whose pink intensity stays nearly constant.

    Near-white source colors can pass the motion match even when the stroke
    fades. Compare both the texel and its neighborhood in premultiplied units.
    A two-level tolerance allows for rounding in both red and green.
    """

    def pigment(src, positions):
        red, green, _, alpha = cv2.split(src.astype(np.float32))
        signal = (red - green) * (alpha / 255)
        return signal[positions], cv2.blur(signal, (5, 5))[positions]

    before, context1 = pigment(first, prev)
    after, context2 = pigment(second, now)
    distance2 = (after - before) ** 2 + (context2 - context1) ** 2
    return np.exp(-distance2 / (2 * 2.0**2))


def local_peak(error):
    local = cv2.boxFilter(error, -1, (13, 13), normalize=True, borderType=cv2.BORDER_CONSTANT)
    _, peak, _, point = cv2.minMaxLoc(local)
    return peak, point


def score_pair(f1, f2, images):
    first, second = images[key(f1)], images[key(f2)]
    # Missing masks must never look like disappearing cloth.
    layers = [i for i in (1, 2) if first[i] is not None and second[i] is not None]
    scores = {LAYERS[i - 1]: None for i in layers}
    if not layers or f1.get("blank") or f2.get("blank"):
        return scores
    if first is second or all(not first[i].any() and not second[i].any() for i in layers):
        return {k: {"score": 0.0, "peak": 0.0, "point": None} for k in scores}
    match = correspondence(first[0], second[0], f1["origin"], f2["origin"])
    if match is None:
        return scores
    prev, now, confidence = match
    pigment = None
    for i in layers:
        before = first[i][prev]
        after = second[i][now]
        active = (before > 0) | (after > 0)
        if not active.any():
            if not first[i].any() and not second[i].any():
                scores[LAYERS[i - 1]] = {"score": 0.0, "peak": 0.0, "point": None}
            continue
        idx = active & (before != after)
        error = np.zeros(second[0].shape[:2], np.float32)
        if idx.any():
            y, x = now[0][idx], now[1][idx]
            weights = np.abs(before[idx].astype(np.float32) - after[idx]) * confidence[idx]
            error[y, x] = np.maximum.reduce(list(colors.impacts(second[0][y, x], weights).values()))
        peak, (x, y) = local_peak(error)
        # Pick the strongest changed texel in the window for atlas navigation.
        top, left = max(0, y - 6), max(0, x - 6)
        _, _, _, (cx, cy) = cv2.minMaxLoc(error[top : y + 7, left : x + 7])
        point = atlas_point(f2, left + cx, top + cy) if peak else None
        scores[LAYERS[i - 1]] = {
            "score": round(peak, 3),
            "peak": round(float(error.max()), 3),
            "point": point,
            "matched": int(active.sum()),
        }
        # Keep the raw score, flag and location intact. This is a second
        # reading for review only, never a reason to suppress a candidate.
        if round(peak, 3) >= LOCAL_THRESHOLD:
            if pigment is None:
                pigment = pigment_confidence(first[0], second[0], prev, now)
            error[now] *= pigment
            same, _ = local_peak(error)
            scores[LAYERS[i - 1]]["stable_pigment_score"] = round(same, 3)
    return scores


def analyze(clips, images, progress=print):
    metrics = {}
    pairs = {}
    reports = []
    for n, clip in enumerate(clips):
        if n % 25 == 0:
            progress(f"Comparing clip {n + 1}/{len(clips)}")
        frames = clip["frames"]
        rows = []
        for f in frames:
            k = key(f)
            if k not in metrics:
                a, m, p = images[k]
                metrics[k] = {name: measures(a, mask) for name, mask in zip(LAYERS, (m, p))}
            rows.append({**f, **metrics[k]})
        checks = []
        for i, j in transitions(clip):
            f, g = frames[i], frames[j]
            pair = (key(f), key(g), tuple(np.subtract(f["origin"], g["origin"])))
            if pair not in pairs:
                pairs[pair] = score_pair(f, g, images)
            changes = {}
            for layer, score in pairs[pair].items():
                a, b = rows[i][layer], rows[j][layer]
                delta = {
                    k: round(b[k] - a[k], 5)
                    for k in ("coverage", "pink", "soft")
                    if a[k] is not None and b[k] is not None
                }
                flags = [
                    label
                    for label, limit in (("coverage", 0.25), ("pink", 0.25), ("soft", 0.35))
                    if abs(delta.get(label, 0)) >= limit
                ]
                if score and score["score"] >= LOCAL_THRESHOLD:
                    flags.insert(0, "local")
                changes[layer] = {"delta": delta, "match": score, "flags": flags}
            priority = max(
                (q["match"]["score"] for q in changes.values() if q["match"]), default=0.0
            )
            checks.append(dict(start=i, end=j, score=priority, **changes))
        reports.append(
            {
                **clip,
                "frames": rows,
                "transitions": checks,
                "bounds": canvas(frames, images),
                "score": max(s["score"] for s in checks),
            }
        )
    return sorted(reports, key=lambda r: (-r["score"], r["name"]))


def encode(rgba, saved, prediction):
    """Store straight RGB separately from alpha to avoid browser rounding at soft edges."""
    rgb = np.zeros((len(rgba), rgba.shape[1] * 2, 3), np.uint8)
    rgb[:, : rgba.shape[1]] = rgba[:, :, :3]
    aux = rgb[:, rgba.shape[1] :]
    aux[:, :, 0] = rgba[:, :, 3]
    if saved is not None:
        aux[:, :, 1] = saved
    if prediction is not None:
        aux[:, :, 2] = prediction
    ok, data = cv2.imencode(".png", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
    if not ok:
        raise ValueError("Cannot encode frame")
    return base64.b64encode(data).decode("ascii")


def viewer(target, reports, images, profile):
    encoded = {}
    clips = []
    for report in reports:
        frames = []
        for f in report["frames"]:
            k = key(f)
            if k not in encoded:
                encoded[k] = (len(encoded), encode(*images[k]))
            frames.append({**f, "image": encoded[k][0]})
        clips.append({**report, "frames": frames})
    data = json.dumps(
        {"clips": clips, "images": [image for _, image in encoded.values()], "profile": profile},
        allow_nan=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    template = Path(__file__).with_name("animation.html").read_text(encoding="utf8")
    target.write_text(template.replace("__REPORT__", data), encoding="utf8")


def run(
    index=INDEX, *, filters=(), profile=None, limit=None, sheets=SHEETS, work=WORK, progress=print
):
    if limit is not None and limit < 1:
        raise ValueError("Choose a positive number of clips.")
    clips, sizes = read_clips(index, filters)
    images = load_frames(clips, sizes, profile, sheets, progress)
    reports = analyze(clips, images, progress)
    name = profile.stem if profile else None
    folder = work / "animations" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    (folder / "audit.json").write_text(
        json.dumps({"profile": name, "clips": reports}, indent=2, allow_nan=False), encoding="utf8"
    )
    progress(f"Preparing playback for {len(reports[:limit])} clips…")
    target = folder / "review.html"
    viewer(target, reports[:limit], images, name)
    return target

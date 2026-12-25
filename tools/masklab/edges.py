"""Estimate soft cloak coverage from color and opacity near boundaries."""

import cv2
import lightgbm as lgb
import numpy as np
from sampling import choose

HALO = 7
BLOCK = 512


def features(rgba, y, x):
    """Use straight RGB for hue and alpha-weighted neighborhoods for context."""
    r, g, b, alpha = cv2.split(rgba)
    red = cv2.subtract(r, g)
    excess = cv2.subtract(r, b)
    channels = [r, g, b, alpha, red, excess, cv2.subtract(b, g), cv2.subtract(g, b)]
    values = [c[y, x] for c in channels]
    for num, den in ((red, r), (excess, red)):
        values.append(np.rint(255 * np.minimum(1, num[y, x] / np.maximum(1, den[y, x]))))
    local = cv2.merge([red, excess, r])
    weighted = cv2.multiply(local, cv2.merge([alpha] * 3), scale=1 / 255)
    for size in (3, 7, 15):
        window = (size, size)
        opacity = cv2.blur(alpha, window)[y, x]
        means = cv2.blur(weighted, window)[y, x]
        means = np.rint(255 * np.minimum(1, means / np.maximum(1, opacity[:, None])))
        values.extend(means.T)
        values.append(opacity)
        kernel = np.ones(window, np.uint8)
        for plane in (red, alpha):
            values.append(cv2.dilate(plane, kernel)[y, x])
            values.append(cv2.erode(plane, kernel)[y, x])
    return np.column_stack(values).astype(np.uint8)


def sample(rgba, mask, seed):
    """Draw boundaries, their two sides and difficult non-cloak colors."""
    alpha = rgba[:, :, 3]
    visible = alpha > 0
    soft = (mask > 0) & (mask < 255)
    rim = cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, np.ones((7, 7), np.uint8)) > 0
    red = (rgba[:, :, 0] > rgba[:, :, 1]) & (rgba[:, :, 0] > rgba[:, :, 2])
    groups = (
        (soft, 4000),
        (rim & (mask == 255), 3500),
        (rim & (mask == 0), 4000),
        (~rim & ~soft & red, 3000),
    )
    parts = []
    for selected, limit in groups:
        parts.append(choose(selected & visible, limit, seed))
    y, x = np.unravel_index(np.concatenate(parts), mask.shape)
    return np.column_stack([features(rgba, y, x), mask[y, x]])


def fit(samples, threads):
    if not samples:
        return None
    data = np.concatenate(samples)
    target = data[:, -1]
    # A binary-only profile has no evidence for learning a soft transition.
    if np.count_nonzero((target > 0) & (target < 255)) < 64 or not (target == 0).any():
        return None
    train = lgb.Dataset(data[:, :-1].astype(np.float32), label=target / 255.0)
    return lgb.train(
        {
            "objective": "regression",
            "learning_rate": 0.09,
            "num_leaves": 48,
            "min_data_in_leaf": 30,
            "num_threads": threads,
            "verbosity": -1,
            "deterministic": True,
            "force_col_wise": True,
        },
        train,
        num_boost_round=90,
    )


def refine(model, rgba, base, threads):
    """Only revisit supported boundaries, soft predictions and translucent cloth."""
    alpha = rgba[:, :, 3]
    kernel = np.ones((5, 5), np.uint8)
    high = cv2.dilate(base, kernel)
    low = cv2.erode(base, kernel)
    selected = (alpha > 0) & (high >= 64) & ((low < 240) | (alpha < 245))
    result = base.copy()
    h, w = base.shape
    for top in range(0, h, BLOCK):
        for left in range(0, w, BLOCK):
            y, x = np.nonzero(selected[top : top + BLOCK, left : left + BLOCK])
            if not len(y):
                continue
            y += top
            x += left
            y0, x0 = max(0, top - HALO), max(0, left - HALO)
            patch = rgba[y0 : top + BLOCK + HALO, x0 : left + BLOCK + HALO]
            inputs = features(patch, y - y0, x - x0)
            pred = model.predict(inputs.astype(np.float32), num_threads=threads)
            # Regress mask strength directly. The game applies sprite opacity separately.
            result[y, x] = np.rint(255 * np.clip((pred - 0.035) / 0.93, 0, 1))
    return result


def _is_swirl(patch, island):
    """Separate spinning cloth from slashes and ordinary poses, even in faint frames."""
    h, w = island.shape
    r, g, b, alpha = patch[island].astype(np.int16).T
    white = (r > 230) & (g > 230) & (b > 230)
    if white.mean() < 0.2 or (alpha < 175).mean() > 0.5:
        return False
    pink = (r - g > 12) & (r > b) & (b >= g - 3) & (alpha > 30)
    vivid = pink & (r - g > 28)
    # The last crescent is mostly white with only a trace of pink.
    crescent = (white.mean() > 0.78 and vivid.mean() > 0.045) or (
        white.mean() > 0.65 and pink.mean() > 0.13
    )
    if pink.mean() < 0.28 and vivid.mean() < 0.20 and not crescent:
        return False
    y, x = np.nonzero(island)
    # Long diagonal slashes extend into the corners of their bounding box.
    radius = np.hypot((x + 0.5) / w - 0.5, (y + 0.5) / h - 0.5)
    if (radius > 0.52).mean() >= 0.03 or np.median(radius) <= 0.32:
        return False
    center = island[2 * h // 5 : 3 * h // 5, 2 * w // 5 : 3 * w // 5]
    if center.mean() <= 0.25:
        return (vivid & (r < 150)).mean() <= 0.01
    # In the wind-up Hornet is visible inside the ring. Require a bright
    # perimeter with its own pink streaks and dark fabric only in the center.
    return (
        center.mean() > 0.9
        and (pink & (radius < 0.25) & (r < 155)).mean() > 0.02
        and (pink & (radius > 0.32)).mean() > 0.08
        and ((radius > 0.31) & (r < 166) & (alpha > 32)).mean() < 0.01
    )


def _ramp(value, low, high):
    u = np.clip((value - low) / (high - low), 0, 1)
    return u * u * (3 - 2 * u)


def _has_ink(r, alpha, island):
    return ((r[island] < 24) & (alpha[island] > 180)).mean() > 0.05


def _neighbors(field):
    return cv2.boxFilter(
        field.astype(np.uint8), -1, (5, 5), normalize=False, borderType=cv2.BORDER_CONSTANT
    )


def smooth_fraction(patch, island, sample):
    """Measure gradual pigment slopes on a boolean sample of the island pixels."""
    pigment = cv2.subtract(patch[:, :, 0], patch[:, :, 1]) * island
    slope = cv2.morphologyEx(pigment, cv2.MORPH_GRADIENT, np.ones((5, 5), np.uint8))
    gradient = slope[island][sample]
    return ((gradient > 3) & (gradient < 32)).mean()


def refine_overlay(patch, island, proposal):
    """Separate cloth from a violet overlay or white motion trail on the same sprite."""
    if not proposal[island].any():
        return
    r, g, b, alpha = cv2.split(patch.astype(np.float32))
    red = r - g
    # White light raises all three channels together. The proportion of blue
    # in the remaining pigment distinguishes cloth from magenta effects.
    blue = (b - g) / np.maximum(1, red)
    core = island & (red > 22) & (blue >= 0.09) & (blue <= 0.32) & (alpha > 64) & (proposal >= 128)
    if core.sum() < 40:
        return

    def near(mask, radius):
        width = 2 * radius + 1
        return cv2.dilate(mask.astype(np.uint8), np.ones((width, width), np.uint8)) > 0

    violet = island & (red > 24) & (blue > 0.8) & (blue < 1.15) & (alpha > 125) & (g > 65)
    if violet.sum() >= 100:
        # Only adjust an existing boundary next to an actual pink light.
        # Purple tools elsewhere in the frame must not dim a dark red fold.
        boundary = island & near(violet, 9)
        selected = (
            boundary
            & (proposal > 0)
            & (red > 12)
            & (r < 235)
            & ((proposal >= 64) | near(core, 7) | (blue > 0.65))
        )
        # A separate tool can touch the same island. Require a band of
        # intermediate colors where the violet and cloth actually blend.
        if (selected & (blue > 0.35) & (blue < 0.8)).sum() < 24:
            return
        confidence = _ramp(red, 12, 30) * _ramp(alpha, 64, 210) * _ramp(blue, 0.19, 0.4)
        target = 255 * (1 - _ramp(blue, 0.33, 0.88))
        proposal[selected] = np.rint((proposal + confidence * (target - proposal))[selected])

        # The dark rim of a tendril can have nearly equal red and blue.
        # Suppress isolated violet votes but keep the brighter blended band.
        partial = boundary & (alpha > 32) & (proposal > 0) & (proposal < 255)
        votes = _neighbors(island & (proposal >= 192) & (alpha > 64))
        weak = partial & (r >= 16) & (r < 135) & (blue > 0.55) & (votes < 5)
        proposal[weak] = np.rint(proposal[weak] * (1 - _ramp(blue[weak], 0.55, 0.84)))
        proposal[partial & (r <= b) & (r >= 16) & (red > 0) & (proposal < 180)] = 0

        # On the other side of the rim, trust saturated red only beside
        # confident cloth. Never bridge a gap through the light itself.
        cloth = _neighbors(core & (proposal >= 210) & (alpha > 120) & (r < 170))
        fold = (
            partial
            & (cloth >= 4)
            & (red > 20)
            & (red > 0.31 * r)
            & (blue >= 0.06)
            & (blue < 0.33)
            & (alpha > 160)
            & (r < 155)
        )
        proposal[fold] += np.minimum(96, 255 - proposal[fold])
        return

    # Broad translucent white smears with some dark material, little opaque
    # ink and nearby predicted cloth. Skip isolated blades, spins and crisp poses.
    if (
        (g[island] > 218).mean() <= 0.22
        or (alpha[island] < 245).mean() <= 0.30
        or _has_ink(r, alpha, island)
        or (r[island] < 78).mean() < 0.02
    ):
        return
    bright = (
        island
        & (r >= 145)
        & (alpha > 80)
        & (red > 25)
        & (blue > 0.12)
        & (blue < 0.29)
        & (proposal > 80)
    )
    # A few pale pixels next to a large white web or a dark slash are
    # insufficient evidence that the cloth itself is in motion.
    count = bright.sum()
    if count < max(64, island.sum() * 0.01) or count < (core & (r < 140)).sum():
        return
    selected = island & near(bright, 19) & (red >= 4) & (b >= g - 1)
    confidence = (
        _ramp(r, 92, 165)
        * _ramp(alpha, 45, 156)
        * (1 - _ramp(blue, 0.27, 0.5))
        * _ramp(blue, -0.08, 0.07)
    )
    # Cap noisy peaks using the surrounding pigment on this island. Do
    # not spread color into white pixels or multiply coverage by opacity.
    weight = island * _ramp(alpha, 35, 155)
    mean = cv2.GaussianBlur(red * weight, (5, 5), 1) / np.maximum(
        cv2.GaussianBlur(weight, (5, 5), 1), 1e-6
    )
    target = 255 * _ramp(red, 4, 29)
    gain = confidence * np.maximum(0, target - proposal)
    ceiling = 255 * _ramp((red + mean) / 2, 4, 29)
    gain = np.minimum(gain, np.maximum(0, ceiling - proposal))
    proposal[selected] = np.rint((proposal + gain)[selected])

    # Quantization can erase the small blue-green difference on a pale pink
    # streak. Require nearby pigment and an existing prediction on the streak.
    tied = selected & (g == b) & (proposal > 0) & (proposal < 255)
    if tied.any():
        votes = island & (red > 12) & (blue >= 0) & (blue < 0.35) & (proposal > 128)
        support = _neighbors(votes)[tied].astype(np.float32)
        confidence = _ramp(support, 4, 13) * _ramp(alpha[tied], 48, 180)
        limit = np.minimum(target[tied], ceiling[tied])
        extra = confidence * np.clip(limit - proposal[tied], 0, 48)
        proposal[tied] += np.rint(extra).astype(np.uint8)


def _shadow_limit(r, red):
    # Near black, a few levels of RGB noise can hide the pigment entirely.
    return 1 - _ramp(r, 7, 27) * (1 - _ramp(red, 2, 10))


def _refine_ink(patch, island, proposal, sample, warm_prop, ink_style):
    """Resolve weak red pigment along the ink of a sharp, outlined pose."""
    partial = island & (proposal > 0) & (proposal < 255) & (patch[:, :, 3] > 32)
    if not partial.any():
        return
    cloth = _neighbors(sample & (proposal >= 210))[partial]
    r, g, b, alpha = patch[partial].astype(np.float32).T
    red = r - g
    p = proposal[partial].astype(np.float32)

    # In a flat fill, tiny votes on almost black ink create a faint halo.
    # Preserve uncertain shading in textured cloth and around warm props.
    warm = warm_prop[island].mean()
    _, counts = np.unique(patch[sample].view(np.uint32), return_counts=True)
    flat = counts.max() > counts.sum() / 3
    spill = (red <= 0) & (b > r) & (r < 16)
    if ink_style == "outline" or (flat and warm < 0.1):
        spill |= (red <= 2) & (r < 7)
    # A reviewed fold can run through the black line. Preserve the model's
    # weak votes there. For a bare outline, clean spill but skip both lifts.
    if ink_style != "preserve":
        p[spill & (p < 32)] = 0
    if ink_style == "outline":
        proposal[partial] = p
        return

    # Bound the lift by the red pigment that remains after mixing with ink.
    supported = (cloth >= 4) & (red >= 3) & (r <= 16) & (alpha > 120)
    fold = supported & (red > 0.25 * r) & (g > 0) & (b >= g - 1) & (p >= 8) & (p < 112)
    target = 255 * _ramp(red, 1, 10) * _ramp(r - b, -1, 4)
    p += fold * np.clip(target - p, 0, 32)

    # When brown scenery dominates, the prop filter can also attenuate
    # nearby folds. Require a red-to-violet hue on the cloth side only.
    if not flat and warm > 0.2:
        contact = (
            (cloth >= 4)
            & (r <= 30)
            & (alpha > 160)
            & (red >= 4)
            & (red > 0.22 * r)
            & (b >= g)
            & (b - g < 0.55 * red)
        )
        lift = np.clip(192 - p, 0, 48) * _ramp(red, 3, 7)

        # Gray shells and metal can also look warm. Unless both brown and
        # cloth are substantial, stay within the pigment estimate. Deep
        # red (both other channels below half red) still supports a fold.
        brown = warm_prop & (cv2.subtract(patch[:, :, 1], patch[:, :, 2]) >= 10)
        if sample.sum() < 0.02 * island.sum() or brown[island].mean() <= 0.1:
            # Contact already requires blue >= green.
            lift = np.where(b < 0.5 * r, lift, np.minimum(lift, np.maximum(target - p, 0)))
        p += contact * lift
    proposal[partial] = np.rint(p)


def refine_folds(patch, island, proposal, *, ink_style=None):
    """Separate shadowed fabric from warm props and neutral highlights in place."""
    partial = island & (proposal > 0) & (proposal < 255) & (patch[:, :, 3] > 8)
    if not partial.any():
        return
    r, g, b, alpha = cv2.split(patch.astype(np.float32))
    red = r - g
    supported = island & (red > 20) & (r > b + 8) & (alpha >= 120) & (proposal >= 128)
    if not supported.any():
        return

    core = island & (alpha > 120) & (red > 18) & (r > b + 6) & (b >= g + 2) & (r < 170)
    cloth = _neighbors(core & (proposal >= 210))[partial]
    warm_prop = (g > b + 4) & (alpha > 160) & (r < 180) & (r > g) & (g >= 20)
    brown = _neighbors(island & warm_prop)[partial]
    has_ink = _has_ink(r, alpha, island)

    # Broad shading on an opaque prop can have the same slope as fabric.
    # Discount crisp outlines and fade in the correction across borderline poses.
    sample = core & (proposal >= 128)
    blurred = 0.0
    crisp = False
    if has_ink and sample.sum() >= 64:
        slope = smooth_fraction(patch, island, sample[island])
        if (alpha[island] < 245).mean() >= 0.125:
            ink = ((r[island] < 20) & (alpha[island] > 200)).mean()
            blurred = _ramp(slope * (1 - ink), 0.225, 0.275)
        crisp = slope <= 0.25 and (g[island] > 220).mean() >= 0.05
    if blurred:
        bright = island & (red > 0.32 * r) & (b - g >= 0.08 * red) & (b - g <= 0.32 * red)
        bright_votes = _neighbors(bright & (alpha > 160) & (proposal >= 192))[partial]

    r, g, b, alpha = patch[partial].astype(np.float32).T
    red = r - g
    saturation = red / np.maximum(r, 1)
    p = proposal[partial].astype(np.float32)

    # Recover a partially masked fold only beside confident cloth. Cap the
    # increase and respect the same shadow limit as the first calibration.
    fold = (
        (cloth > 0)
        & (p >= 128)
        & (alpha > 160)
        & (r < 155)
        & (red >= 6)
        & (saturation > 0.31)
        & (b >= g)
        & (b - g <= 0.34 * red)
    )
    target = 255 * np.minimum(_ramp(red, 0, 9), _shadow_limit(r, red))
    gain = fold * np.clip(target - p, 0, 64)
    if blurred:
        # Bright pink can have the same red channel as glare. Require
        # saturated pigment and strong neighboring predictions.
        lit = bright[partial] & (r >= 155) & (bright_votes >= 9) & (p >= 128)
        lift = lit * _ramp(saturation, 0.32, 0.42) * np.minimum(64, 255 - p)

        # Dark blurred folds can be more violet than the main fill. Taper
        # toward black, weak predictions and the edge of the supporting cloth.
        dark = (
            (r < 80)
            & (red >= 6)
            & (b >= g)
            & (b - g <= 0.65 * red)
            & ((b > g) | (saturation > 0.25))
        )
        confidence = (
            _ramp(cloth.astype(np.float32), 0, 5)
            * _ramp(saturation, 0.16, 0.30)
            * _ramp(red, 4, 10)
            * _ramp(p, 24, 112)
        )
        shadow = dark * confidence * np.clip(255 * _shadow_limit(r, red) - p, 0, 96)
        gain = np.maximum(gain, blurred * _ramp(alpha, 112, 224) * (lift + shadow))

    # Equal green and blue can be cloth or a warm prop at an antialiased
    # boundary. Require several distinctly brown pixels before reducing it.
    warm = (brown >= 3) & (g >= b) & (alpha > 160) & (r > 12) & (r < 100)
    remove = warm * np.minimum(96, p) * (1 - _ramp(saturation, 0.20, 0.31))

    # Preserve near-black ink and opaque, slightly red folds. On washed-out
    # sprites even a few levels of red may be a real translucent stroke.
    pale = (saturation < 0.12) & (red <= 5) & (alpha > 32) & (alpha < 245)
    neutral = (p < 128) & (b >= g) & (r > 5) & ((r > 15) | (red >= 4)) & ((r <= b) | pale)
    residual = 0 if has_ink else 3 * np.maximum(red, 0)
    remove = np.maximum(remove, neutral * np.maximum(0, p - residual))
    proposal[partial] = np.rint(p + gain - remove)
    if crisp:
        _refine_ink(patch, island, proposal, sample, warm_prop, ink_style)


def recover_pink_folds(patch, island, proposal):
    """Recover missed interiors on crisp poses with brightly lit pink fabric."""
    r, g, b, alpha = cv2.split(patch)
    # Check for a bright fill the model already recognizes, a white head
    # and dark ink. Exclude washed-out flashes and motion trails.
    seed = island & (r > 165) & (alpha > 200) & (cv2.subtract(r, g) > 64) & (proposal >= 192)
    if seed.sum() < 48:
        return
    if (
        (alpha[island] < 200).mean() > 0.25
        or ((r[island] < 24) & (alpha[island] > 180)).mean() < 0.10
        or ((g[island] > 225) & (alpha[island] > 180)).mean() < 0.10
    ):
        return

    red = cv2.subtract(r, g).astype(np.float32)
    blue = (b.astype(np.float32) - g) / np.maximum(red, 1)
    pink = (red > 0.38 * r) & (blue >= 0.07) & (blue <= 0.31)
    if (seed & pink).sum() < 48:
        return
    # Some shaded folds are more violet. Only include dark, saturated
    # shades here, keeping bright pink light and metal out of the fill.
    shadow = (red > 0.50 * r) & (r <= 145) & (blue >= 0.46) & (blue <= 0.72)
    fabric = island & (red >= 24) & (alpha >= 160) & (pink | shadow)
    # Require independent model support on each connected patch of pigment.
    # A needle or black line can separate two folds on the same sprite.
    count, labels = cv2.connectedComponents(fabric.astype(np.uint8))
    size = np.bincount(labels.ravel(), minlength=count)
    votes = np.bincount(labels[fabric & (proposal >= 64)], minlength=count)
    supported = votes >= np.maximum(5, 0.15 * size)
    selected = supported[labels] & (proposal < 255)
    coverage = _ramp(red[selected], 24, 46) * _ramp(alpha[selected].astype(np.float32), 160, 230)
    proposal[selected] = np.maximum(proposal[selected], np.rint(255 * coverage))


def _stroke_coverage(patch, support):
    r, g, b, alpha = cv2.split(patch.astype(np.float32))
    pink = np.clip(r - (0.75 * g + 0.25 * b), 0, 62)
    reliable = support * _ramp(alpha, 4, 30) * _ramp(r - b, -8, 1)
    # Interpolate noisy low-alpha RGB from the same stroke, never from padding.
    weight = cv2.GaussianBlur(reliable, (7, 7), 1.1)
    mean = cv2.GaussianBlur(pink * reliable, (7, 7), 1.1) / np.maximum(weight, 1e-6)
    field = cv2.bilateralFilter(reliable * pink + (1 - reliable) * mean, 7, 16, 1.3)
    coverage = _ramp(field, 2, 26) * _ramp(pink, 2, 8) * _ramp(alpha, 1, 11)
    coverage *= _ramp(r - b, -8, 3) * (r - g > 3)
    coverage *= _ramp(r, 10, 52)
    return np.rint(255 * coverage).astype(np.uint8)


def apply_stroke(rgba, proposal, rejected, roi, support):
    """Recompute the pink stroke and release just its support from the sprite veto."""
    proposal[roi][support] = _stroke_coverage(rgba[roi], support)[support]
    if rejected is not None:
        rejected[roi][support] = False


def _is_bright_streak(patch, island):
    """A white slash can carry pink highlights without any underlying dark fabric."""
    r, g, b, alpha = patch[island].astype(np.int16).T
    white = (r > 230) & (g > 230) & (b > 230)
    if white.mean() < 0.35:
        return False
    dark = (r < 178) & (r - g > 24) & (r > b + 4) & (alpha > 40)
    return dark.sum() < 16 and ((r - g > 12) & (r > b) & (b >= g - 3)).mean() > 0.02


def suppress_spill(rgba, proposal):
    """Dampen weak coverage on warm props and isolated, nearly black outlines."""
    r, g, b, alpha = cv2.split(rgba)
    brown = (cv2.subtract(g, b) > 2) & (r < 104) & (alpha > 0)
    ink = (r < 16) & (cv2.subtract(r, g) < 2) & (cv2.subtract(r, b) < 2)
    # Keep dark folds near confident cloth, except where brown straps cross it.
    window = np.ones((7, 7), np.uint8)
    near_brown = cv2.dilate(brown.astype(np.uint8), window) > 0
    isolated = cv2.dilate(proposal, window) < 235
    weak = ink & (isolated | near_brown) & (proposal < 80)
    selected = (alpha > 0) & (proposal > 0) & (weak | (brown & (proposal < 192)))
    p = proposal[selected].astype(np.float32)
    taper = np.where(brown[selected], _ramp(p, 60, 192), _ramp(p, 24, 80))
    proposal[selected] = np.rint(p * (taper + (1 - taper) * p / 255))


def calibrate_fabric(rgba, proposal):
    """Adjust partial weights using nearby fabric and neutral surfaces, in place."""
    alpha = rgba[:, :, 3]
    y, x = np.nonzero((proposal > 0) & (proposal < 255) & (alpha > 0))
    if not len(y):
        return

    # Count supporting pixels in a 5x5 window. Invisible RGB must not vote.
    r, g, b, a = cv2.split(rgba)
    red = cv2.subtract(r, g)
    visible = a > 48
    cloth = visible & (red >= 10) & (r > b) & (cv2.subtract(g, b) <= 2) & (proposal >= 180)
    gray = visible & (red < 3) & (g >= 10)

    def count(field):
        return cv2.boxFilter(field.astype(np.uint8), -1, (5, 5), normalize=False)[y, x]

    near_cloth = count(cloth) >= 9
    near_gray = count(gray) >= 2
    local_red = cv2.blur(cv2.multiply(red, a, scale=1 / 255), (5, 5))[y, x]
    r, g, b, a = rgba[y, x].astype(np.float32).T
    d = r - g
    p = proposal[y, x].astype(np.float32)

    # Reinforce only confident, saturated interiors. Keep pale effects and
    # isolated red specks out of this correction.
    fabric = (
        near_cloth
        & (p >= 215)
        & (a >= 175)
        & (r < 170)
        & (r > b + 3)
        & (b >= g - 2)
        & (d >= 11)
        & (d > 0.31 * r)
    )
    # A dark line can be an interior fold. Remove weak tint only against
    # nearby neutral material or on a fringe with no measurable local red.
    spill = (
        (p < 128)
        & (d < 2)
        & (r - b < 2)
        & ((near_gray & (local_red < 5)) | ((a < 175) & (local_red == 0)))
    )
    # At a dark edge, fade the ceiling in as RGB becomes reliable. Limit
    # each correction and never multiply the mask itself by sprite alpha.
    ceiling = 255 * _shadow_limit(r, d)
    excess = np.clip(p - ceiling, 0, 48) * ((a >= 175) & (r < 48))
    remove = np.maximum(excess, np.minimum(p, 64) * spill)
    proposal[y, x] = np.rint(p + fabric * (255 - p) * p / 255 - remove)


def _limit_gray_flash(r, g, b, alpha, island, proposal):
    """Keep a flat, faded fill from acquiring bright patches between its folds."""
    gray = (np.abs(r - g) < 4) & (r < 170) & (alpha > 190)
    if gray.mean() < 0.20:
        return False
    p = proposal[island]
    red = r - g
    core = (alpha > 200) & (red > 20) & (b >= g + 3) & (b - g <= 0.35 * red) & (p >= 128)
    if core.sum() < 100:
        return False
    saturation = red[core] / r[core]
    if np.percentile(saturation, 90) > 0.30 or saturation.std() > 0.03:
        return False
    # A gray veil lifts the ink and dilutes the red. Use the lower end of
    # the predicted fill only where most of it already has partial coverage.
    # Leave strong predictions alone unless the color is severely diluted.
    low, median = np.percentile(p[core], (20, 50))
    limit = 128 + 127 * _ramp(np.median(saturation), 0.15, 0.20)
    if median < 192:
        limit = min(limit, low)
    limit = round(limit)
    if p.max() <= limit:
        return False
    proposal[island] = np.minimum(p, limit)
    return True


def _refine_flash(patch, island, proposal):
    """Separate faded poses with gray ink from uniformly red attack flashes."""
    r, g, b, alpha = patch[island].astype(np.float32).T
    d = r - g
    # A flash lifts black outlines and replaces most fabric colors with
    # equal green and blue. Require independent cloth evidence from the model.
    if (
        (r < 25).mean() > 0.03
        or (alpha < 200).mean() > 0.25
        or (np.minimum(np.minimum(r, g), b) > 225).mean() < 0.075
    ):
        return False
    if ((d > 12) & (np.abs(g - b) <= 4)).mean() < 0.65:
        return _limit_gray_flash(r, g, b, alpha, island, proposal)
    current = proposal[island].astype(np.float32)
    if (current >= 128).mean() < 0.12:
        return False
    coverage = _ramp(d, 4, 29) * _ramp(alpha, 4, 48) * _ramp(r - b, 1, 8)
    # In moderately lit frames the pale metal core remains distinguishable.
    # With an intense flash the whole cloak can be just as bright as the needle.
    moderate = (r < 173).mean() > 0.05
    if moderate:
        coverage *= 1 - _ramp(r, 173, 220) * (1 - _ramp(d / np.maximum(1, r), 0.12, 0.24))
    target = 255 * coverage
    if current.sum() >= 0.95 * target.sum():
        if not moderate:
            return False
        # Total coverage can look right while the needle is tinted and its
        # red border is too faint. Trust bright metal for removal, but only
        # strengthen uncertain edges below the highlight, never empty pixels.
        weight = _ramp(r, 150, 185) * _ramp(alpha, 48, 160)
        delta = np.minimum(target - current, 0)
        rim = (r >= 180) & (r < 210) & (target >= 128)
        if current[rim].sum() < 0.95 * target[rim].sum():
            # Maximum confidence in an adjustment at half coverage.
            # Preserve both empty pixels and already solid interiors.
            p = current / 255
            gain = 4 * p * (1 - p) * (1 - _ramp(r, 195, 210))
            delta += gain * np.clip(target - current, 0, 64)
        target = current + weight * delta
    updated = np.rint(target)
    if np.array_equal(current, updated):
        return False
    proposal[island] = updated
    return True


def route_effects(rgba, proposal, rejected):
    """Refine flash poses and route isolated spins around the sprite veto in place."""
    alpha = rgba[:, :, 3]
    _, labels, boxes, _ = cv2.connectedComponentsWithStats((alpha > 8).astype(np.uint8))
    count = flashes = 0
    for k, (x, y, w, h, area) in enumerate(boxes[1:], 1):
        if area < 1024:
            continue
        roi = np.s_[y : y + h, x : x + w]
        island = labels[roi] == k
        swirl = min(w, h) >= 0.85 * max(w, h) and _is_swirl(rgba[roi], island)
        if not swirl and area >= 1500 and _refine_flash(rgba[roi], island, proposal[roi]):
            flashes += 1
            continue
        if not swirl and (rejected is None or not _is_bright_streak(rgba[roi], island)):
            continue
        # Expand only into the faint fringe of this component. Other visible
        # components inside the same rectangle retain their own predictions.
        roi = np.s_[max(0, y - 4) : y + h + 4, max(0, x - 4) : x + w + 4]
        island = labels[roi] == k
        fringe = cv2.dilate(island.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
        support = island | (fringe & (alpha[roi] > 0) & (alpha[roi] <= 8))
        if not swirl:
            rejected[roi][support] = True
            continue
        apply_stroke(rgba, proposal, rejected, roi, support)
        count += 1
    return count, flashes


class _Cloth:
    """Read all votes from the same prediction, so a repair cannot seed another."""

    def __init__(self, patch, island, proposal):
        self.patch = patch
        self.island = island
        self.prediction = proposal
        self.result = proposal.astype(np.float32)
        self.r, self.g, self.b, self.alpha = cv2.split(patch.astype(np.float32))
        r, g, b, alpha = self.r, self.g, self.b, self.alpha
        self.red = r - g
        self.saturation = self.red / np.maximum(r, 1)
        self.blue = (b - g) / np.maximum(self.red, 1)
        self.seed = (
            island
            & (self.red > 20)
            & (self.saturation > 0.32)
            & (self.blue >= 0.05)
            & (self.blue <= 0.39)
            & (alpha > 165)
            & (r <= 165)
            & (proposal >= 128)
        )
        self.votes = _neighbors(self.seed)
        self.warm = island & (g > b + 4) & (r > g) & (g >= 20) & (alpha > 160)
        self.prop = self.warm[island].mean()
        self.white = (g[island] > 220).mean()
        self.ink = ((r < 24) & (alpha > 180))[island].mean()
        self.soft = (alpha[island] < 245).mean()

    def fill_gaps(self):
        """Fill only connected red patches with independent evidence of cloth."""
        fabric = (
            self.island
            & (self.alpha > 120)
            & (self.red >= 20)
            & (self.saturation > 0.36)
            & (self.blue >= 0)
            & (self.blue <= 0.31)
            & (self.r < 170)
        )
        count, labels = cv2.connectedComponents(fabric.astype(np.uint8))
        size = np.bincount(labels.ravel(), minlength=count)
        votes = np.bincount(labels[fabric & self.seed], minlength=count)
        supported = votes >= np.maximum(20, size * 0.3)
        # Reach beyond a small neighborhood only for missing interiors of large folds.
        missing = (self.prediction < 128) & (size[labels] >= 96)
        fill = fabric & supported[labels] & ((self.votes >= 7) | missing)
        weight = _ramp(self.red[fill], 20, 38) * _ramp(self.alpha[fill], 120, 240)
        self.result[fill] = np.maximum(self.result[fill], 255 * weight)

    def separate_props(self):
        """Keep warm objects and violet tendrils out of neighboring cloth."""
        r, g, b, alpha = self.r, self.g, self.b, self.alpha
        if self.prop > 0.1:
            cut = (
                self.island
                & (_neighbors(self.warm) >= 5)
                & (g >= b)
                & (self.votes == 0)
                & (self.saturation < 0.35)
                & (alpha > 120)
            )
            if self.white >= 0.04:
                cut &= (r >= 120) & (self.saturation < 0.12)
            self.result[cut] = 0
        violet = (
            self.island
            & (self.red > 24)
            & (self.blue > 0.8)
            & (self.blue < 1.15)
            & (alpha > 125)
            & (g > 65)
        )
        if violet.sum() < 100:
            return False
        near = self.island & (cv2.dilate(violet.astype(np.uint8), np.ones((19, 19), np.uint8)) > 0)
        cut = near & (alpha > 64) & (r >= 16) & (self.blue > 0.75) & (r < 128) & (self.votes < 5)
        self.result[cut] *= 1 - _ramp(self.blue[cut], 0.75, 0.95)
        mix = (
            near
            & (r > 16)
            & (r < 90)
            & (self.votes >= 4)
            & (self.red > 10)
            & (self.prediction >= 64)
            & (self.blue > 0.35)
            & (self.blue < 0.7)
            & (alpha > 160)
        )
        self.result[mix] = np.minimum(255, self.result[mix] + 72)
        return True

    def shade(self, style):
        """Limit changes to dark folds by pigment, local support and reviewed ink style."""
        r, g, b, alpha = self.r, self.g, self.b, self.alpha
        red, sat, blue = self.red, self.saturation, self.blue
        p, result = self.prediction, self.result
        _, counts = np.unique(self.patch[self.seed].view(np.uint32), return_counts=True)
        dominant = counts.max() / counts.sum()
        fraction = counts.sum() / self.island.sum()
        pigment = 255 * _ramp(red, 1, 10) * _ramp(r - b, -1, 4)
        dark = self.island & (p > 0) & (alpha > 160) & (r < 26)
        if self.white > 0.15 and dominant > 1 / 3 and style != "preserve":
            cut = dark & (red <= 4) & (p < 180) & (p >= 75) & (sat < 0.55)
            if style == "feather":
                # Keep intermediate coverage through a soft seam, but leave
                # the ordinary trim on the far side of a warm prop.
                seam = cut & ((self.votes > 0) | (_neighbors(self.warm) < 5))
                result[seam] = np.minimum(255, result[seam] + 4)
                cut &= ~seam
            result[cut] -= np.clip(result[cut] - pigment[cut], 0, 6)
        if style == "outline":
            cut = dark & (red <= 5)
            result[cut] -= np.clip(result[cut] - pigment[cut], 0, 32)
        elif style != "preserve" or self.prop > 0.05:
            brown = (
                (self.warm & (g >= b + 10))[self.island].mean() > 0.1
                and fraction > 0.02
                and self.white > 0.04
                and self.soft > 0.11
                and self.ink < 0.35
                and dominant < 1 / 3
            )
            shaded = (
                self.prop < 0.1
                and 0.2 < dominant < 1 / 3
                and self.white > 0.2
                and self.soft > fraction > 0.2
            )
            fold = (
                dark
                & (g > 0)
                & (b >= g)
                & (blue < 0.6)
                & (red >= 3)
                & (sat > 0.25)
                & (self.votes >= 5)
            )
            if brown or shaded:
                if not brown:
                    fold &= (red >= 5) & (p >= 128) & (sat > 0.35)
                goal = 255 * _shadow_limit(r[fold], red[fold])
                result[fold] += np.clip(goal - result[fold], 0, 40)
            else:
                fold &= (red >= 5) & (p >= 48) & (p < 170) & (sat > 0.31) & (blue < 0.4)
                if style == "feather":
                    # The other side of a thin line can pick up red from the
                    # cloth. Taper it when at most one quarter of the 5x5
                    # neighborhood supports the fold.
                    fringe = fold & (self.votes <= 6)
                    result[fringe] -= np.clip(pigment[fringe] - result[fringe], 0, 4)
                    fold &= ~fringe
                result[fold] += np.clip(pigment[fold] - result[fold], 0, 4)
        if style == "preserve" and fraction > 0.04 and dominant < 0.95:
            fold = (
                dark
                & (g > 0)
                & (sat > 0.25)
                & (red >= 2)
                & (blue >= 0)
                & (blue < 0.55)
                & (self.votes >= 6)
            )
            goal = 255 * _shadow_limit(r[fold], red[fold])
            result[fold] += np.clip(goal - result[fold], 0, 20)
        # A saturated crease can be missed entirely even on an outlined sprite.
        crease = (
            self.island
            & (alpha > 200)
            & (red >= 10)
            & (r < 90)
            & (self.votes >= 6)
            & (b >= g - (3 if self.prop > 0.1 else 0))
            & (sat > 0.31)
            & (blue < 0.35)
            & (p < 200)
        )
        result[crease] += np.clip(pigment[crease] - result[crease], 0, 64)

    def finish_ink(self, style):
        """Adjust only existing edge votes. Respect the reviewed direction of the ink."""
        r, g, b, alpha = self.r, self.g, self.b, self.alpha
        p, result = self.prediction, self.result
        red, votes = self.red, self.votes
        edge = self.island & (p > 0)
        if style == "preserve" and self.soft > 0:
            # Weak votes in dark ink and pale highlights are credible next to a fold.
            supported = edge & (votes >= 3)
            shadow = supported & (red <= 2) & (r <= 12) & (alpha > 165) & (p < 90)
            result[shadow] = np.minimum(255, result[shadow] + 8)
            highlight = (
                supported
                & (alpha > 160)
                & (r >= 150)
                & (self.saturation < 0.16)
                & (red >= 5)
                & (g <= b)
                & (self.blue < 0.5)
            )
            result[highlight] = np.minimum(255, result[highlight] + 10)
            # Taper detached translucent color, leaving the supported edge intact.
            fringe = edge & (r > 45) & (alpha < 160) & (votes < 3)
            result[fringe] *= _ramp(alpha[fringe], 20, 180)
        elif style == "outline":
            # Clear isolated votes more aggressively on the darkest part of the line.
            isolated = edge & (r < 60) & (alpha > 150) & (votes <= 3) & (p >= 100) & (p < 230)
            dark = edge & (r < 13) & (alpha > 160) & (p < 128)
            trim = (
                10 * isolated + 20 * (dark & (votes <= 3)) + 32 * (dark & (votes <= 5) & (p >= 95))
            )
            result[edge] = np.maximum(0, result[edge] - trim[edge])

        # Near a gray shell, the warm-prop pass can lift ink like a brown contact.
        # A small fold with little seed evidence is similarly easy to overfill.
        shell = self.prop > 0.2 and (self.warm & (g >= b + 10))[self.island].mean() < 0.05
        small = style == "preserve" and self.seed[self.island].mean() < 0.04 and self.prop < 0.05
        if shell or small:
            rim = edge & (r <= 18) & (red >= 4) & (p >= 120) & (p < 200) & (votes >= 4)
            result[rim] = np.maximum(0, result[rim] - 8)

    def soften_trail(self):
        """Taper recovery at the outer edge. Never start a trail from a zero vote."""
        if self.soft <= 0.4 or self.white <= 0.1 or self.ink >= 0.12 or self.prop >= 0.03:
            return
        if (self.r[self.island] < 78).mean() <= 0.03:
            return
        p = self.prediction
        if self.white > 0.5 and (self.ink >= 0.01 or (p[self.island] >= 192).mean() <= 0.015):
            return
        red, blue, alpha = self.red, self.blue, self.alpha
        lit = (
            self.island
            & (self.r > 145)
            & (red >= 36)
            & (blue >= 0.07)
            & (blue < 0.35)
            & (p >= 12)
            & (alpha > 35)
        )
        bright = lit & (_neighbors(lit & (p >= 64)) >= 4)
        self.result[bright] += np.minimum(255 - self.result[bright], 92) * _ramp(
            alpha[bright], 35, 100
        )
        votes = _neighbors(self.island & (p >= 128) & (red >= 15) & (alpha > 60))
        rim = (
            self.island
            & (alpha > 60)
            & (blue >= 0)
            & (blue < 0.5)
            & (red > 6)
            & (votes >= 6)
            & (p > 0)
            & ((self.saturation > 0.18) | (p >= 128) | (alpha < 240) | (self.white > 0.5))
        )
        target = 255 * np.maximum(
            _ramp(self.saturation[rim], 0.13, 0.34) * _ramp(red[rim], 3, 13), _ramp(red[rim], 6, 33)
        )
        self.result[rim] += np.clip(target - self.result[rim], 0, 55) * _ramp(alpha[rim], 60, 190)


def refine_boundaries(patch, island, proposal, *, ink_style=None):
    """Recover connected cloth before effects, rejections and reviewed strokes."""
    if not proposal[island].any():
        return
    cloth = _Cloth(patch, island, proposal)
    if cloth.seed.sum() >= 48:
        if cloth.ink > 0.05 and cloth.white > 0.04:
            cloth.fill_gaps()
        tendrils = cloth.separate_props()
        if cloth.ink > 0.05 and not tendrils:
            cloth.shade(ink_style)
    if ink_style == "preserve":
        # Do not extend a preserved fold onto neutral metal away from the cloth.
        neutral = (
            island
            & (cloth.r > 60)
            & (cloth.r < 160)
            & (cloth.g >= cloth.b)
            & (cloth.saturation < 0.19)
            & (cloth.votes == 0)
            & (cloth.alpha > 100)
        )
        cloth.result[neutral] *= 0.25
    cloth.soften_trail()
    cloth.finish_ink(ink_style)
    proposal[island] = np.rint(cloth.result[island])

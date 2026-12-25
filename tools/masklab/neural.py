"""Compact Residual U-Net matting predictor for Mask Lab (profile version 8)."""

from __future__ import annotations

import gc
import json
import math
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

import colors
import numpy as np
from feedback import islands
from holdout import Holdout

try:
    import torch
    import torch.nn as nn
    import torch.nn.functional as F

    AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency on CPU-only installs
    torch = None
    nn = None
    F = None
    AVAILABLE = False

VERSION = 8
BASE_CHANNELS = 8
RESIDUAL_CHANNELS = 10
DEFAULT_BASE = 24
CROP_SIZE = 256
WINDOW_SIZE = 288
TILE_SIZE = 512
TILE_STRIDE = 384
FOLDS = 5
LOGIT_EPS = 1e-3


def require_torch():
    if not AVAILABLE:
        raise RuntimeError(
            "PyTorch is required for neural Mask Lab profiles. Install torch into .venv."
        )


def device():
    require_torch()
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def make_features(rgba: np.ndarray) -> np.ndarray:
    """Convert HxWx4 uint8 RGBA into 8xHxW float32 shader-aware features."""
    f = rgba.astype(np.float32) * (1.0 / 255.0)
    a = f[:, :, 3]
    vis = (a > 0.0).astype(np.float32)
    r = f[:, :, 0] * vis
    g = f[:, :, 1] * vis
    b = f[:, :, 2] * vis
    v = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    chroma = v - mn
    red_excess = np.maximum(0.0, r - np.maximum(g, b))
    bg_diff = (b - g) * vis
    sat = chroma / np.maximum(v, 1e-4) * vis
    overlay = np.maximum(0.0, v - chroma / float(colors.UNMIX_SAT)) * vis
    return np.stack([r, g, b, a, red_excess, bg_diff, sat, overlay], axis=0)


if AVAILABLE:

    def make_features_torch(
        rgba_u8: "torch.Tensor", prior_u8: "torch.Tensor | None" = None
    ) -> "torch.Tensor":
        """Vectorized GPU features: (B, 4, H, W) uint8 [+ optional prior] -> (B, 8|10, H, W)."""
        f = rgba_u8.float() * (1.0 / 255.0)
        a = f[:, 3:4]
        vis = (a > 0.0).float()
        r = f[:, 0:1] * vis
        g = f[:, 1:2] * vis
        b = f[:, 2:3] * vis
        v = torch.maximum(torch.maximum(r, g), b)
        mn = torch.minimum(torch.minimum(r, g), b)
        chroma = v - mn
        red_excess = torch.clamp(r - torch.maximum(g, b), min=0.0)
        bg_diff = (b - g) * vis
        sat = chroma / v.clamp_min(1e-4) * vis
        overlay = torch.clamp(v - chroma / float(colors.UNMIX_SAT), min=0.0) * vis
        feats = [r, g, b, a, red_excess, bg_diff, sat, overlay]
        if prior_u8 is not None:
            p = prior_u8.float() * (1.0 / 255.0) * vis
            p_max = F.max_pool2d(p, 3, stride=1, padding=1)
            p_min = -F.max_pool2d(-p, 3, stride=1, padding=1)
            p_grad = (p_max - p_min) * vis
            feats.extend([p, p_grad])
        return torch.cat(feats, dim=1)

    def max_4color_impact_torch(rgba_u8: "torch.Tensor") -> "torch.Tensor":
        """Exact vectorized GPU max channel impact across White/Black/Green/Blue in [0, 1]."""
        f = rgba_u8.float() * (1.0 / 255.0)
        rgb = f[:, :3]
        alpha = f[:, 3:4]
        v = rgb.max(dim=1, keepdim=True).values
        mn = rgb.min(dim=1, keepdim=True).values
        overlay = torch.clamp(v - (v - mn) / float(colors.UNMIX_SAT), min=0.0)
        cv = torch.clamp(v - overlay, min=0.0)
        cmin = torch.clamp(mn - overlay, min=0.0)
        cch = cv - cmin
        best = torch.zeros_like(alpha)
        for preset in colors.CHECKS:
            sat, bright, high = colors.PRESETS[preset]
            peak = torch.clamp(cv * bright, max=1.0)
            if sat:
                low = torch.clamp(cv - sat * cch, min=0.0)
                if bright != 1:
                    low = low * (peak / cv.clamp_min(1e-6))
                shifted = low.repeat(1, 3, 1, 1)
                if isinstance(high, tuple):
                    shifted[:, 1:3] = peak
                else:
                    shifted[:, high : high + 1] = peak
            else:
                shifted = peak.repeat(1, 3, 1, 1)
            recolored = torch.clamp(shifted + overlay, max=1.0)
            imp = (recolored - rgb).abs().max(dim=1, keepdim=True).values * alpha
            best = torch.maximum(best, imp)
        return best

    class ResBlock(nn.Module):
        def __init__(self, in_ch: int, out_ch: int, groups: int = 8):
            super().__init__()
            g1 = min(groups, out_ch)
            while out_ch % g1 != 0:
                g1 -= 1
            self.conv1 = nn.Conv2d(in_ch, out_ch, 3, padding=1, bias=False)
            self.gn1 = nn.GroupNorm(g1, out_ch)
            self.conv2 = nn.Conv2d(out_ch, out_ch, 3, padding=1, bias=False)
            self.gn2 = nn.GroupNorm(g1, out_ch)
            self.skip = nn.Conv2d(in_ch, out_ch, 1, bias=False) if in_ch != out_ch else nn.Identity()

        def forward(self, x):
            h = F.silu(self.gn1(self.conv1(x)), inplace=True)
            h = self.gn2(self.conv2(h))
            return F.silu(h + self.skip(x), inplace=True)

    class DilatedBottleneck(nn.Module):
        """Multi-scale context block so the network sees whole sprites and long trails."""

        def __init__(self, ch: int):
            super().__init__()
            mid = ch // 4
            self.b1 = nn.Conv2d(ch, mid, 3, padding=1, dilation=1, bias=False)
            self.b2 = nn.Conv2d(ch, mid, 3, padding=2, dilation=2, bias=False)
            self.b4 = nn.Conv2d(ch, mid, 3, padding=4, dilation=4, bias=False)
            self.b8 = nn.Conv2d(ch, mid, 3, padding=8, dilation=8, bias=False)
            g = min(8, ch)
            while ch % g != 0:
                g -= 1
            self.gn = nn.GroupNorm(g, ch)
            self.fuse = ResBlock(ch, ch)

        def forward(self, x):
            h = torch.cat([self.b1(x), self.b2(x), self.b4(x), self.b8(x)], dim=1)
            h = F.silu(self.gn(h) + x, inplace=True)
            return self.fuse(h)

    class CloakUNet(nn.Module):
        def __init__(
            self, in_ch: int = BASE_CHANNELS, base: int = DEFAULT_BASE, residual: bool = False
        ):
            super().__init__()
            self.residual = residual
            c1, c2, c3, c4 = base, base * 2, base * 4, base * 8
            self.enc1 = ResBlock(in_ch, c1)
            self.enc2 = ResBlock(c1, c2)
            self.enc3 = ResBlock(c2, c3)
            self.enc4 = ResBlock(c3, c4)
            self.pool = nn.MaxPool2d(2)
            self.bot = DilatedBottleneck(c4)
            self.dec4 = ResBlock(c4 + c4, c3)
            self.dec3 = ResBlock(c3 + c3, c2)
            self.dec2 = ResBlock(c2 + c2, c1)
            self.dec1 = ResBlock(c1 + c1, c1)
            self.head = nn.Conv2d(c1, 1, 1)
            if residual:
                # Start strictly at identity (prior prediction) and learn spatial refinements.
                nn.init.zeros_(self.head.weight)
                nn.init.zeros_(self.head.bias)

        def forward(self, x):
            e1 = self.enc1(x)
            e2 = self.enc2(self.pool(e1))
            e3 = self.enc3(self.pool(e2))
            e4 = self.enc4(self.pool(e3))
            b = self.bot(self.pool(e4))
            d4 = self.dec4(
                torch.cat(
                    [F.interpolate(b, size=e4.shape[-2:], mode="bilinear", align_corners=False), e4],
                    dim=1,
                )
            )
            d3 = self.dec3(
                torch.cat(
                    [F.interpolate(d4, size=e3.shape[-2:], mode="bilinear", align_corners=False), e3],
                    dim=1,
                )
            )
            d2 = self.dec2(
                torch.cat(
                    [F.interpolate(d3, size=e2.shape[-2:], mode="bilinear", align_corners=False), e2],
                    dim=1,
                )
            )
            d1 = self.dec1(
                torch.cat(
                    [F.interpolate(d2, size=e1.shape[-2:], mode="bilinear", align_corners=False), e1],
                    dim=1,
                )
            )
            delta = self.head(d1)
            if self.residual:
                # Channel 8 is prior probability p in [0, 1]. Move smoothly toward 1 (delta>0)
                # or toward 0 (delta<0) in probability space: zero logit blowup and gentle on
                # soft pixels while retaining full [0, 1] reach everywhere.
                prior = x[:, 8:9]
                step = torch.tanh(delta)
                return prior + torch.where(step >= 0.0, step * (1.0 - prior), step * prior)
            return torch.sigmoid(delta)


def _crop_padded(arr: np.ndarray, cy: int, cx: int, size: int) -> np.ndarray:
    """Extract a size x size crop centered at (cy, cx), zero-padded out of bounds."""
    h, w = arr.shape[:2]
    half = size // 2
    y0, x0 = cy - half, cx - half
    y1, x1 = y0 + size, x0 + size
    out = np.zeros((size, size, *arr.shape[2:]), dtype=arr.dtype)
    sy0, sy1 = max(0, y0), min(h, y1)
    sx0, sx1 = max(0, x0), min(w, x1)
    if sy1 > sy0 and sx1 > sx0:
        out[sy0 - y0 : sy1 - y0, sx0 - x0 : sx1 - x0] = arr[sy0:sy1, sx0:sx1]
    return out


def extract_sheet_windows(
    rgba: np.ndarray,
    mask: np.ndarray,
    rng: np.random.Generator,
    *,
    prior: np.ndarray | None = None,
    max_per_sheet: int = 140,
):
    """Extract compact uint8 (5|6, W, W) crops covering positives, soft edges, errors, and negatives."""
    pos_windows = []
    neg_candidates = []
    for roi, island, area in islands(rgba):
        if area < 16:
            continue
        sy, sx = roi
        m_sub = mask[roi]
        p_sub = prior[roi] if prior is not None else None
        pos_pixels = int(np.count_nonzero(island & (m_sub > 0)))
        err_pixels = (
            int(np.count_nonzero(island & (np.abs(m_sub.astype(np.int16) - p_sub.astype(np.int16)) >= 12)))
            if p_sub is not None
            else 0
        )
        if pos_pixels > 0 or err_pixels >= 8:
            focus = island & ((m_sub > 0) | ((p_sub > 0) if p_sub is not None else False))
            ys, xs = np.nonzero(focus)
            if not len(ys):
                continue
            py0, py1 = int(ys.min()) + sy.start, int(ys.max()) + sy.start
            px0, px1 = int(xs.min()) + sx.start, int(xs.max()) + sx.start
            h_span = py1 - py0 + 1
            w_span = px1 - px0 + 1
            ny = max(1, math.ceil(h_span / 200))
            nx = max(1, math.ceil(w_span / 200))
            ys_centers = np.linspace(py0 + h_span / (2 * ny), py1 - h_span / (2 * ny), ny)
            xs_centers = np.linspace(px0 + w_span / (2 * nx), px1 - w_span / (2 * nx), nx)
            soft = island & (m_sub > 0) & (m_sub < 255)
            trans = island & (rgba[roi][:, :, 3] < 245) & (m_sub > 0)
            has_soft = int(soft.sum()) >= 12 or int(trans.sum()) >= 12
            wt = 3.0 if err_pixels >= 20 else (2.0 if (has_soft or err_pixels >= 6) else 1.0)
            for cy in ys_centers:
                for cx in xs_centers:
                    pos_windows.append((int(round(cy)), int(round(cx)), wt))
            if (has_soft or err_pixels >= 12) and max(h_span, w_span) > 120:
                if err_pixels >= 12 and p_sub is not None:
                    diff_m = island & (np.abs(m_sub.astype(np.int16) - p_sub.astype(np.int16)) >= 12)
                    sy_s, sx_s = np.nonzero(diff_m)
                else:
                    sy_s, sx_s = np.nonzero(soft if soft.any() else trans)
                idx = int(rng.integers(len(sy_s)))
                pos_windows.append((int(sy_s[idx]) + sy.start, int(sx_s[idx]) + sx.start, wt))
        else:
            sub_rgba = rgba[roi][island]
            r = sub_rgba[:, 0].astype(np.int16)
            g = sub_rgba[:, 1].astype(np.int16)
            b = sub_rgba[:, 2].astype(np.int16)
            warm = int(np.count_nonzero((r - np.maximum(g, b)) > 8))
            pink = int(np.count_nonzero((r > 130) & (b > g + 10)))
            score = warm * 2 + pink * 3 + min(area, 4000) * 0.05
            cy = (sy.start + sy.stop) // 2
            cx = (sx.start + sx.stop) // 2
            neg_candidates.append((score, cy, cx))

    if len(pos_windows) > max_per_sheet:
        high_pos = [w for w in pos_windows if w[2] > 1.0]
        plain_pos = [w for w in pos_windows if w[2] <= 1.0]
        high_pos.sort(key=lambda w: -w[2])
        keep_high = high_pos[: max_per_sheet * 3 // 4]
        rem = max_per_sheet - len(keep_high)
        if len(plain_pos) > rem:
            idx = rng.choice(len(plain_pos), size=rem, replace=False)
            plain_pos = [plain_pos[i] for i in idx]
        pos_windows = keep_high + plain_pos

    neg_candidates.sort(key=lambda t: -t[0])
    max_neg = min(len(neg_candidates), max(20, min(60, len(pos_windows) + 12)))
    windows = list(pos_windows)
    for score, cy, cx in neg_candidates[:max_neg]:
        windows.append((cy, cx, 1.5 if score > 100 else 1.0))

    ch = 6 if prior is not None else 5
    items = []
    for cy, cx, weight in windows:
        c_rgba = _crop_padded(rgba, cy, cx, WINDOW_SIZE)
        if not c_rgba[:, :, 3].any():
            continue
        c_mask = _crop_padded(mask, cy, cx, WINDOW_SIZE)
        packed = np.empty((ch, WINDOW_SIZE, WINDOW_SIZE), dtype=np.uint8)
        packed[:4] = np.transpose(c_rgba, (2, 0, 1))
        packed[4] = c_mask
        if prior is not None:
            packed[5] = _crop_padded(prior, cy, cx, WINDOW_SIZE)
        items.append((packed, weight))
    return items


def _state_to_fp16(state_dict: dict) -> dict[str, np.ndarray]:
    out = {}
    for k, v in state_dict.items():
        arr = v.detach().cpu().numpy()
        out[k] = arr.astype(np.float16) if arr.dtype == np.float32 else arr
    return out


def _load_state_from_npz(saved, prefix: str, model: "CloakUNet", dev):
    state = {}
    for k in model.state_dict():
        arr = saved[prefix + k]
        t = torch.from_numpy(arr.astype(np.float32) if arr.dtype == np.float16 else arr)
        state[k] = t.to(dev)
    model.load_state_dict(state)
    model.eval()
    return model


def _loss_fn(pred, target, vis, weight_map, prior=None):
    """Calibrated 4-color weighted L1 + smooth gradient L1 in probability space."""
    w = weight_map * vis
    denom = w.sum().clamp_min(1.0)
    l1 = (torch.abs(pred - target) * w).sum() / denom

    # Visible finite-difference gradient matching (sharp ink edges + smooth blur ramps)
    vx = vis[:, :, :, 1:] * vis[:, :, :, :-1]
    vy = vis[:, :, 1:, :] * vis[:, :, :-1, :]
    gx_p = pred[:, :, :, 1:] - pred[:, :, :, :-1]
    gx_t = target[:, :, :, 1:] - target[:, :, :, :-1]
    gy_p = pred[:, :, 1:, :] - pred[:, :, :-1, :]
    gy_t = target[:, :, 1:, :] - target[:, :, :-1, :]
    wx = (weight_map[:, :, :, 1:] + weight_map[:, :, :, :-1]) * 0.5 * vx
    wy = (weight_map[:, :, 1:, :] + weight_map[:, :, :-1, :]) * 0.5 * vy
    grad_l1 = (torch.abs(gx_p - gx_t) * wx).sum() / wx.sum().clamp_min(1.0) + (
        torch.abs(gy_p - gy_t) * wy
    ).sum() / wy.sum().clamp_min(1.0)

    loss = 0.72 * l1 + 0.28 * grad_l1
    if prior is not None:
        # Mild conservative regularizer where prior already matches target prevents drift.
        agree = ((torch.abs(prior - target) < (2.0 / 255.0)).float()) * vis
        drift = (torch.abs(pred - prior) * agree).sum() / agree.sum().clamp_min(1.0)
        loss = loss + 0.12 * drift
    return loss


def _train_single_fold(
    train_crops,
    *,
    base: int,
    residual: bool,
    steps: int,
    batch_size: int,
    lr: float,
    seed: int,
    dev,
    progress=None,
    label="",
):
    torch.manual_seed(seed)
    np.random.seed(seed)
    rng = np.random.default_rng(seed)
    in_ch = RESIDUAL_CHANNELS if residual else BASE_CHANNELS
    model = CloakUNet(in_ch, base, residual=residual).to(dev)
    ema = CloakUNet(in_ch, base, residual=residual).to(dev)
    ema.load_state_dict(model.state_dict())
    ema.eval()

    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=steps, eta_min=lr * 0.02)
    use_amp = dev.type == "cuda"
    amp_dtype = torch.bfloat16 if (use_amp and torch.cuda.is_bf16_supported()) else torch.float16
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp and amp_dtype == torch.float16)

    probs = np.array([r for _, r in train_crops], dtype=np.float64)
    probs /= probs.sum()
    n_crops = len(train_crops)
    margin = WINDOW_SIZE - CROP_SIZE
    ch = 6 if residual else 5

    model.train()
    ema_decay = 0.994
    batch_np = np.empty((batch_size, ch, CROP_SIZE, CROP_SIZE), dtype=np.uint8)
    for step in range(1, steps + 1):
        idxs = rng.choice(n_crops, size=batch_size, replace=True, p=probs)
        for bi, idx in enumerate(idxs):
            packed = train_crops[idx][0]
            oy = int(rng.integers(0, margin + 1)) if margin > 0 else 0
            ox = int(rng.integers(0, margin + 1)) if margin > 0 else 0
            batch_np[bi] = packed[:, oy : oy + CROP_SIZE, ox : ox + CROP_SIZE]

        t_u8 = torch.from_numpy(batch_np).to(dev, non_blocking=True)
        k = int(rng.integers(0, 4))
        if k:
            t_u8 = torch.rot90(t_u8, k, dims=(2, 3))
        if rng.random() < 0.5:
            t_u8 = torch.flip(t_u8, dims=(3,))
        if rng.random() < 0.5:
            t_u8 = torch.flip(t_u8, dims=(2,))

        rgba_u8 = t_u8[:, :4]
        mask_u8 = t_u8[:, 4:5]
        prior_u8 = t_u8[:, 5:6] if residual else None
        with torch.no_grad():
            x = make_features_torch(rgba_u8, prior_u8)
            tgt = mask_u8.float() * (1.0 / 255.0)
            vis = (rgba_u8[:, 3:4] > 0).float()
            imp = max_4color_impact_torch(rgba_u8)
            m_max = F.max_pool2d(tgt, 5, stride=1, padding=2)
            m_min = -F.max_pool2d(-tgt, 5, stride=1, padding=2)
            rim = ((m_max - m_min) > 1e-3).float()
            soft = ((mask_u8 > 0) & (mask_u8 < 255)).float()
            trans = ((rgba_u8[:, 3:4] > 0) & (rgba_u8[:, 3:4] < 245)).float()
            w = 1.0 + 4.0 * imp + 3.0 * rim + 4.0 * soft + 2.5 * trans
            prior_f = (prior_u8.float() * (1.0 / 255.0)) if residual else None

        opt.zero_grad(set_to_none=True)
        if use_amp:
            with torch.amp.autocast("cuda", dtype=amp_dtype):
                pred = model(x)
                loss = _loss_fn(pred, tgt, vis, w, prior=prior_f)
        else:
            pred = model(x)
            loss = _loss_fn(pred, tgt, vis, w, prior=prior_f)
        scaler.scale(loss).backward()
        scaler.unscale_(opt)
        torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
        prev_scale = scaler.get_scale()
        scaler.step(opt)
        scaler.update()
        step_ran = not scaler.is_enabled() or scaler.get_scale() >= prev_scale
        if step_ran:
            sched.step()
            d = min(ema_decay, (1.0 + step) / (10.0 + step))
            with torch.no_grad():
                for ep, p in zip(ema.parameters(), model.parameters()):
                    ep.mul_(d).add_(p, alpha=1.0 - d)

        if progress and (step % max(1, steps // 4) == 0 or step == steps):
            progress(f"{label} step {step}/{steps}  loss={loss.item():.4f}")

    ema.eval()
    del model, opt, sched
    if dev.type == "cuda":
        torch.cuda.empty_cache()
    return ema


def _hann_window(size: int) -> np.ndarray:
    w1 = np.hanning(size + 2)[1:-1].astype(np.float32)
    w2 = np.outer(w1, w1)
    return np.maximum(w2, 1e-3)


def _forward_tta_stack(model: "CloakUNet", x_t: "torch.Tensor", use_amp: bool, amp_dtype, tta: bool):
    """Return list of probability tensors across TTA orientations for mean + uncertainty."""
    transforms = (
        (lambda t: t, lambda t: t),
        (lambda t: torch.flip(t, dims=(3,)), lambda t: torch.flip(t, dims=(3,))),
        (lambda t: torch.flip(t, dims=(2,)), lambda t: torch.flip(t, dims=(2,))),
        (lambda t: torch.flip(t, dims=(2, 3)), lambda t: torch.flip(t, dims=(2, 3))),
    )
    used = transforms if tta else transforms[:1]
    outs = []
    for fwd, inv in used:
        inp = fwd(x_t)
        if use_amp:
            with torch.amp.autocast("cuda", dtype=amp_dtype):
                p = model(inp)
        else:
            p = model(inp)
        outs.append(inv(p).float().squeeze(1).cpu().numpy())
    return outs


def predict_models(
    models: list["CloakUNet"],
    rgba: np.ndarray,
    progress=None,
    *,
    prior: np.ndarray | None = None,
    dev=None,
    tta: bool = True,
    conf_tau: float | None = 0.05,
    return_std: bool = False,
):
    """Overlap-tile inference with raised-cosine blending, 4x TTA, and confidence gating."""
    require_torch()
    dev = dev or device()
    h, w = rgba.shape[:2]
    alpha = rgba[:, :, 3]
    if not alpha.any():
        empty = np.zeros((h, w), np.uint8)
        return (empty, np.zeros((h, w), np.float32)) if return_std else empty

    win = _hann_window(TILE_SIZE)
    use_amp = dev.type == "cuda"
    amp_dtype = torch.bfloat16 if (use_amp and torch.cuda.is_bf16_supported()) else torch.float16
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp and amp_dtype == torch.float16)

    ys = list(range(0, max(1, h - TILE_SIZE + 1), TILE_STRIDE))
    if not ys or ys[-1] + TILE_SIZE < h:
        ys.append(max(0, h - TILE_SIZE))
    xs = list(range(0, max(1, w - TILE_SIZE + 1), TILE_STRIDE))
    if not xs or xs[-1] + TILE_SIZE < w:
        xs.append(max(0, w - TILE_SIZE))

    need_std = return_std or (prior is not None and conf_tau is not None)
    acc_mean = np.zeros((h, w), dtype=np.float32)
    acc_sq = np.zeros((h, w), dtype=np.float32) if need_std else None
    acc_w = np.zeros((h, w), dtype=np.float32)

    active_tiles = []
    for y0 in ys:
        y1 = min(h, y0 + TILE_SIZE)
        for x0 in xs:
            x1 = min(w, x0 + TILE_SIZE)
            if alpha[y0:y1, x0:x1].any():
                active_tiles.append((y0, y1, x0, x1))

    batch_limit = 8 if dev.type == "cuda" else 2
    with torch.inference_mode():
        for start in range(0, len(active_tiles), batch_limit):
            if progress:
                progress(f"Predicting (U-Net)   {start / max(1, len(active_tiles)):.0%}")
            chunk = active_tiles[start : start + batch_limit]
            raw = np.zeros((len(chunk), 4, TILE_SIZE, TILE_SIZE), dtype=np.uint8)
            raw_p = (
                np.zeros((len(chunk), 1, TILE_SIZE, TILE_SIZE), dtype=np.uint8)
                if prior is not None
                else None
            )
            for bi, (y0, y1, x0, x1) in enumerate(chunk):
                raw[bi, :, : y1 - y0, : x1 - x0] = np.transpose(rgba[y0:y1, x0:x1], (2, 0, 1))
                if raw_p is not None:
                    raw_p[bi, 0, : y1 - y0, : x1 - x0] = prior[y0:y1, x0:x1]
            p_t = torch.from_numpy(raw_p).to(dev) if raw_p is not None else None
            x_t = make_features_torch(torch.from_numpy(raw).to(dev), p_t)
            preds_all = []
            for m in models:
                preds_all.extend(_forward_tta_stack(m, x_t, use_amp, amp_dtype, tta))

            stack = np.stack(preds_all, axis=0)  # (M*TTA) x B x T x T
            mean_p = stack.mean(axis=0)
            var_p = stack.var(axis=0) if need_std else None

            for bi, (y0, y1, x0, x1) in enumerate(chunk):
                th, tw = y1 - y0, x1 - x0
                wt = win[:th, :tw]
                acc_mean[y0:y1, x0:x1] += mean_p[bi, :th, :tw] * wt
                if need_std:
                    acc_sq[y0:y1, x0:x1] += var_p[bi, :th, :tw] * wt
                acc_w[y0:y1, x0:x1] += wt

    valid = acc_w > 0
    prob = np.zeros((h, w), dtype=np.float32)
    prob[valid] = acc_mean[valid] / acc_w[valid]
    prob[alpha == 0] = 0.0

    std = None
    if need_std:
        std = np.zeros((h, w), dtype=np.float32)
        std[valid] = np.sqrt(np.maximum(0.0, acc_sq[valid] / acc_w[valid]))
        std[alpha == 0] = 0.0

    if prior is not None:
        prior_f = prior.astype(np.float32) * (1.0 / 255.0)
        if conf_tau is not None and std is not None:
            gate = np.clip(1.0 - std / float(conf_tau), 0.0, 1.0)
            prob = prior_f + gate * (prob - prior_f)
        # Preserve zero-spill on connected sprite islands the prior rejected entirely.
        for roi, isl, _ in islands(rgba):
            if not (prior[roi][isl] > 0).any():
                prob[roi][isl] = 0.0

    prob[prob < (1.5 / 255.0)] = 0.0
    prob[prob > (253.5 / 255.0)] = 1.0
    mask = np.rint(np.clip(prob * 255.0, 0.0, 255.0)).astype(np.uint8)

    if return_std:
        return mask, std
    return mask


def build(
    target: Path,
    sources: list[Path],
    progress=print,
    *,
    prior_map: dict[str, np.ndarray] | None = None,
    base_archive: Path | None = None,
    base: int = DEFAULT_BASE,
    steps: int = 1800,
    batch_size: int = 24,
    lr: float = 1.5e-3,
    folds: int = FOLDS,
):
    """Train a version-8 K-fold Residual or Standalone U-Net archive."""
    require_torch()
    from model import fingerprint, read_pair

    residual = prior_map is not None
    holdout = Holdout()
    records = {}
    crops_by_key = {}
    rng = np.random.default_rng(20261224)

    for i, source in enumerate(sources, 1):
        progress(f"Extracting crops {i}/{len(sources)}   {source.parent.name}/{source.name}")
        rgba, mask = read_pair(source)
        if mask is None:
            progress(f"Skipped missing or unreviewed blank mask for {source.name}")
            continue
        key = fingerprint(rgba)
        if holdout.reserved(source, rgba, key):
            progress(f"Reserved for benchmark, skipping {source.parent.name}/{source.name}")
            continue
        label = sha256(mask).hexdigest()
        if key in records:
            if records[key]["mask"] != label:
                raise ValueError(
                    f"Identical artwork with conflicting masks. Select just one of "
                    f"{records[key]['path']} and {source}."
                )
            continue
        prior = prior_map[key] if residual else None
        items = extract_sheet_windows(rgba, mask, rng, prior=prior)
        if not items:
            continue
        crops_by_key[key] = items
        records[key] = {"path": str(source.resolve()), "mask": label}

    keys = sorted(records)
    if not keys:
        raise ValueError("Select a labelled, nonempty sheet outside the benchmark.")

    k_folds = min(folds, len(keys))
    assignments = {k: i % k_folds for i, k in enumerate(keys)}
    dev = device()
    total_crops = sum(len(v) for v in crops_by_key.values())
    mode = "Residual U-Net" if residual else "Standalone U-Net"
    progress(f"Training {mode} (base={base}, {k_folds} folds, {total_crops} crops) on {dev}…")

    in_ch = RESIDUAL_CHANNELS if residual else BASE_CHANNELS
    payload = {
        "version": VERSION,
        "holdout": holdout.version,
        "records": json.dumps(records),
        "assignments": json.dumps(assignments),
        "folds": k_folds,
        "arch": json.dumps({"in_ch": in_ch, "base": base, "residual": residual}),
    }
    if base_archive is not None:
        payload["base_archive"] = np.frombuffer(base_archive.read_bytes(), dtype=np.uint8)

    for fold in range(k_folds):
        train_keys = [k for k in keys if assignments[k] != fold] if k_folds > 1 else keys
        train_crops = [c for k in train_keys for c in crops_by_key[k]]
        ema = _train_single_fold(
            train_crops,
            base=base,
            residual=residual,
            steps=steps,
            batch_size=batch_size,
            lr=lr,
            seed=1000 + fold * 97,
            dev=dev,
            progress=progress,
            label=f"Fold {fold + 1}/{k_folds}",
        )
        for name, arr in _state_to_fp16(ema.state_dict()).items():
            payload[f"fold_{fold}__{name}"] = arr
        del ema, train_crops
        gc.collect()

    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        np.savez_compressed(tmp, **payload)
    Path(tmp.name).replace(target)
    return records


def build_residual(
    target: Path,
    sources: list[Path],
    base_archive: Path,
    progress=print,
    *,
    base: int = DEFAULT_BASE,
    steps: int = 1200,
    batch_size: int = 24,
    lr: float = 1.2e-3,
    folds: int = FOLDS,
):
    """Build a self-contained v8 Residual U-Net using strictly held-out base_archive priors."""
    require_torch()
    import model

    # Unwrap an already-v8 residual profile so retraining never nests archives.
    resolved_base = base_archive
    if model.profile_version(base_archive) == VERSION:
        inner = model._residual_base_path(base_archive)
        if inner is None:
            raise ValueError("Cannot build a residual profile from a standalone neural archive.")
        resolved_base = inner

    holdout = Holdout()
    prior_map = {}
    for i, source in enumerate(sources, 1):
        rgba, mask = model.read_pair(source)
        if mask is None:
            continue
        key = model.fingerprint(rgba)
        if holdout.reserved(source, rgba, key) or key in prior_map:
            continue
        progress(f"Computing held-out base prior {i}/{len(sources)}   {source.parent.name}/{source.name}")
        res = model.review(resolved_base, source, progress=lambda _: None, use_decisions=False)
        prior_map[key] = res.proposal

    return build(
        target,
        sources,
        progress,
        prior_map=prior_map,
        base_archive=resolved_base,
        base=base,
        steps=steps,
        batch_size=batch_size,
        lr=lr,
        folds=folds,
    )


def load_fold_models(profile: Path, key: str, dev=None):
    """Load strictly held-out fold model for known artwork, or full fold ensemble for unseen."""
    require_torch()
    dev = dev or device()
    with np.load(profile, allow_pickle=False) as saved:
        if int(saved["version"]) != VERSION:
            raise ValueError(f"Expected neural profile version {VERSION}")
        records = json.loads(str(saved["records"]))
        assignments = json.loads(str(saved["assignments"]))
        k_folds = int(saved["folds"])
        arch = json.loads(str(saved["arch"]))
        held_out = key in records
        if held_out:
            if len(records) == 1:
                raise ValueError(
                    "This is the only training image. Add another sheet for independent review."
                )
            fold_ids = [assignments[key]]
        else:
            fold_ids = list(range(k_folds))
        models = []
        for f in fold_ids:
            m = CloakUNet(arch["in_ch"], arch["base"], residual=arch.get("residual", False)).to(dev)
            _load_state_from_npz(saved, f"fold_{f}__", m, dev)
            models.append(m)
    return models, held_out, arch


def predict_profile(
    profile: Path,
    rgba: np.ndarray,
    progress=print,
    *,
    prior: np.ndarray | None = None,
    tta: bool = True,
    return_std: bool = False,
):
    from model import fingerprint

    key = fingerprint(rgba)
    dev = device()
    models, held_out, arch = load_fold_models(profile, key, dev=dev)
    if arch.get("residual", False) and prior is None:
        raise ValueError("Residual neural profile requires a base prior mask.")
    out = predict_models(
        models,
        rgba,
        progress,
        prior=prior if arch.get("residual", False) else None,
        dev=dev,
        tta=tta,
        return_std=return_std,
    )
    if return_std:
        return out[0], out[1], held_out
    return out, held_out

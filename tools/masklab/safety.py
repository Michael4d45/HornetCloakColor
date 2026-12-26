"""Stage model replacements and check them against a snapshot of the live profile."""

import json
import shutil
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import file_digest
from pathlib import Path
from tempfile import NamedTemporaryFile

import animation
import benchmarking as bench
import colors
import cv2
import ink_update
import numpy as np
from animation_index import INDEX
from feedback import DECISIONS, islands
from model import (
    SHEETS,
    WORK,
    build,
    discover,
    fingerprint,
    mask_path,
    read_pair,
    review,
    training_paths,
)


def digest(path):
    if path.exists():
        with path.open("rb") as f:
            return file_digest(f, "sha256").hexdigest()
    return None


def _is_unbenchmarked(path):
    """Fail closed: only profiles explicitly tagged unbenchmarked may retrain without stock sheets."""
    try:
        with np.load(path, allow_pickle=False) as saved:
            return "unbenchmarked" in saved and bool(saved["unbenchmarked"])
    except (OSError, ValueError, zipfile.BadZipFile):
        return False


def _mark_unbenchmarked(path):
    if not zipfile.is_zipfile(path):
        return
    with np.load(path, allow_pickle=False) as saved:
        data = {k: saved[k] for k in saved.files}
    data["unbenchmarked"] = np.array(True)
    ink_update.save_npz(path, **data)


def compare_sprites(rgba, expected, before, after):
    """Measure only changed pixels, separately for each connected sprite."""
    changed = (before != after) & (rgba[:, :, 3] > 0)
    if not changed.any():
        return []
    rim = cv2.morphologyEx(expected, cv2.MORPH_GRADIENT, np.ones((5, 5), np.uint8)) > 0
    rows = []
    for roi, island, _ in islands(rgba):
        diff = changed[roi] & island
        if not diff.any():
            continue
        pixels = rgba[roi][diff]
        e = expected[roi][diff].astype(np.int16)
        loss = abs(after[roi][diff] - e) - abs(before[roi][diff] - e)
        # Float64 accumulation keeps the sign stable for nearly tied sprites.
        impact = np.maximum.reduce(list(colors.impacts(pixels, np.ones_like(e)).values()))
        edge = rim[roi][diff]
        delta = {
            "tint": float(np.dot(loss.astype(np.float64), impact)),
            "mask": int(loss.sum()),
            "edge": int(loss[edge].sum()),
            "soft": int(loss[(e > 0) & (e < 255)].sum()),
            "translucent": int(loss[edge & (pixels[:, 3] < 245)].sum()),
            "spill": int(loss[e == 0].sum()),
        }
        y, x = roi
        rows.append(
            {
                "box": list(map(int, (x.start, y.start, x.stop, y.stop))),
                "pixels": len(e),
                "delta": delta,
                "worse": [k for k, v in delta.items() if v > 0],
            }
        )
    return rows


def audit(previous, candidate, paths, sheets, index, progress):
    """Reuse the two predictions as animation layers to compare identical frame matches."""
    clips, sizes = animation.read_clips(index) if index.exists() else ([], {})
    required = {p.resolve() for p in training_paths(previous)}
    frames = {}
    for clip in clips:
        for f in clip["frames"]:
            path = (sheets / f["sheet"]).resolve()
            if not path.is_relative_to(sheets.resolve()):
                raise ValueError("Clip outside the sheet folder.")
            frames.setdefault(path, {})[animation.key(f)] = f
    paths = [Path(p).resolve() for p in paths]
    images, rows, seen = {}, [], set()
    checked = None

    def predict(profile, source, pair):
        return review(profile, source, lambda _: None, pair=pair, proposal_only=True).proposal

    with ThreadPoolExecutor(max_workers=2) as pool:
        for i, path in enumerate(paths, 1):
            pair = rgba, expected = read_pair(path)
            if expected is None and path in required:
                raise ValueError(f"Previous training mask unavailable for {path}")
            if expected is None and path not in frames:
                continue
            progress(f"Checking sheet {i}/{len(paths)}   {path.parent.name}/{path.name}")

            # Predictions depend on the artwork and saved mask, never on the path. Copies of a sheet
            # usually sort together, so reusing the last answer avoids storing masks for all sheets.
            pixels = fingerprint(rgba), None if expected is None else fingerprint(expected)
            if pixels != checked:
                before, after = pool.map(predict, (previous, candidate), [path] * 2, [pair] * 2)
                if expected is not None:
                    changes = compare_sprites(rgba, expected, before, after)
                checked = pixels
            if expected is not None:
                rows.append({"source": str(path), "changes": changes})
            for k, f in frames.get(path, {}).items():
                if f["sheet"] in sizes and list(rgba.shape[1::-1]) != sizes[f["sheet"]]:
                    raise ValueError(f"Outdated animation index for {path}")
                images[k] = tuple(animation.unpack(im, f) for im in (rgba, before, after))
                seen.add(path)
            del pair, rgba, expected
    if frames.keys() - seen:
        raise ValueError("Indexed artwork missing. Refresh the clip index before retraining.")
    added = []
    for clip in animation.analyze(clips, images, progress):
        for t in clip["transitions"]:
            flags = set(t["prediction"]["flags"]) - set(t["saved"]["flags"])
            if flags:
                added.append(
                    {
                        "clip": clip["name"],
                        "start": t["start"],
                        "end": t["end"],
                        "flags": sorted(flags),
                    }
                )
    losses = sum(bool(item["worse"]) for row in rows for item in row["changes"])
    return {"sheets": rows, "worse_sprites": losses, "clips": len(clips), "new_flags": added}


def check_benchmark(candidate, baseline, folder, sheets, progress):
    report = bench.run(candidate, against=baseline, work=folder, sheets=sheets, progress=progress)
    data = json.loads(report.read_text(encoding="utf8"))
    changes = data.get("changes", {})
    failures = set(bench.regressions(changes))
    for name, delta in changes.items():
        if any(delta.get(k, 0) > 0 for k in ("edge_mae", "soft_mae", "translucent_mae")):
            failures.add(name)
    return {
        "report": str(report),
        "worse_cases": sorted(failures),
        "spill": data["summary"]["negative_spill_px"],
    }


def train(
    target,
    sources,
    progress=print,
    *,
    against=None,
    work=WORK,
    sheets=SHEETS,
    index=INDEX,
    use_neural=False,
    standalone=False,
    steps=1200,
):
    """Publish one complete archive or leave the live model intact."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder = work / "retraining" / target.stem / stamp
    folder.mkdir(parents=True)
    previous = folder / "previous" / target.name
    candidate = folder / "candidate" / target.name
    report = folder / "checks.json"
    state = {"status": "checking", "profile": target.stem, "neural": bool(use_neural)}
    progress(f"Training checks in {folder}")

    def save():
        report.write_text(json.dumps(state, indent=2, allow_nan=False) + "\n", encoding="utf8")

    try:
        sources = [Path(p).resolve() for p in sources]
        live = digest(target)
        paths = list(sources)
        if live:
            previous.parent.mkdir()
            shutil.copy2(target, previous)
            if digest(previous) != live:
                raise ValueError("Profile changed during backup.")
            paths += training_paths(previous)
        paths = sorted({p.resolve() for p in paths + discover(sheets)})
        inputs = [target, index, DECISIONS, *paths, *map(mask_path, paths)]
        if against:
            inputs.append(against)
        snapshot = {p: digest(p) for p in inputs}
        if snapshot[target] != live:
            raise ValueError("Profile changed during setup.")
        state.update(previous=live, sources=list(map(str, sources)))
        save()
        if use_neural:
            import neural

            if standalone:
                records = neural.build(candidate, sources, progress, steps=steps)
            else:
                if live:
                    base_arc = previous
                else:
                    base_arc = folder / "base" / target.name
                    build(base_arc, sources, progress)
                records = neural.build_residual(candidate, sources, base_arc, progress, steps=steps)
        else:
            records = build(candidate, sources, progress)
        has_stock_sheets = all((sheets / name).is_file() for name in bench.Holdout().paths)
        previous_unbenchmarked = bool(live) and _is_unbenchmarked(previous)
        skip_benchmark = (
            not against and not has_stock_sheets and (not live or previous_unbenchmarked)
        )
        if skip_benchmark:
            _mark_unbenchmarked(candidate)
        state["candidate"] = digest(candidate)
        baseline = None
        if live and not skip_benchmark:
            baseline = bench.run(
                previous, work=folder / "previous", sheets=sheets, progress=progress
            )
        checks = []
        if not skip_benchmark:
            checks.append(
                check_benchmark(
                    candidate, baseline or against, folder / "candidate", sheets, progress
                )
            )
        else:
            # A new custom-skin profile (or retraining one created without stock sheets) skips the
            # stock benchmark; replacements of benchmarked profiles always require the benchmark.
            state["benchmark_skipped"] = "Custom profile trained without the four benchmark source sheets."
            progress(state["benchmark_skipped"])
        if live and against:
            checks.append(
                check_benchmark(candidate, against, folder / "requested", sheets, progress)
            )
        state["benchmarks"] = checks
        save()
        if live:
            state.update(audit(previous, candidate, paths, sheets, index, progress))
        if (
            any(row["worse_cases"] or row["spill"] for row in checks)
            or state.get("worse_sprites")
            or state.get("new_flags")
        ):
            state["status"] = "rejected"
            raise ValueError(f"Profile unchanged. Candidate failed validation. See {report}")
        if (
            digest(previous) != live
            or any(digest(p) != v for p, v in snapshot.items())
            or digest(candidate) != state["candidate"]
        ):
            raise ValueError("Profile, candidate or review inputs changed during training.")
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete=False) as f:
            tmp = Path(f.name)
        try:
            shutil.copyfile(candidate, tmp)
            if digest(tmp) != state["candidate"] or digest(target) != live:
                raise ValueError("Concurrent profile change. Retry training.")
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        state["status"] = "promoted"
        return records
    except Exception as exc:
        if state["status"] == "checking":
            state["status"] = "incomplete"
        state["error"] = str(exc)
        raise
    finally:
        save()
        progress(f"Training {state['status']}   {report}")

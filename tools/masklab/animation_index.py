"""Read local tk2d timing and packing metadata. All pixels come from Mask Lab sheets."""

import json
import re

from model import SHEETS, SUFFIX, WORK
from PIL import Image

INDEX = WORK / "animations" / "clips.json"


def frame_info(definition, source, size):
    """Convert Unity bottom-left UVs to top-left PNG pixels and pivot-relative origins."""
    w, h = size
    uv = definition["uvs"]
    points = definition["positions"]
    if len(uv) != 4 or len(points) != 4:
        raise ValueError("Only rectangular sprites are supported.")
    xs = [round(q["x"] * w) for q in uv]
    ys = [round((1 - q["y"]) * h) for q in uv]
    x, y, right, bottom = min(xs), min(ys), max(xs), max(ys)
    if right - x == 3 and bottom - y == 3 and xs[1] < xs[0]:
        # Empty animation holds in tk2d use an inverted padding rectangle.
        return {"name": definition["name"], "sheet": source, "blank": True, "origin": [0, 0]}
    # tk2d stores either a regular quad or a reflection in the counterdiagonal.
    if xs == [x, right, x, right] and ys == [bottom, bottom, y, y]:
        packed = False
    elif xs == [x, x, right, right] and ys == [bottom, y, bottom, y]:
        packed = True
    else:
        raise ValueError("Unsupported packing for " + definition["name"])
    tx, ty = (definition["texelSize"][k] for k in ("x", "y"))
    if tx <= 0 or ty <= 0 or not (0 <= x < right <= w and 0 <= y < bottom <= h):
        raise ValueError("Invalid geometry for " + definition["name"])
    return {
        "name": definition["name"],
        "sheet": source,
        "box": [x, y, right, bottom],
        "packed": packed,
        "origin": [
            round(min(q["x"] for q in points) / tx),
            round(-max(q["y"] for q in points) / ty),
        ],
    }


def numbered(folder, sheets):
    """Only standalone frames. A numbered dump can actually be an entire atlas."""
    groups = {}
    for p in sorted(folder.glob("*" + SUFFIX)):
        stem = p.name[: -len(SUFFIX)]
        match = re.fullmatch(r"(.+?)(\d{4})", stem)
        if not match:
            continue
        with Image.open(p) as im:
            w, h = im.size
        groups.setdefault(match[1], []).append((int(match[2]), p, w, h))
    for name, items in groups.items():
        if len(items) < 2 or any(
            i != items[0][0] + j or max(w, h) > 1024 or (w, h) != items[0][2:]
            for j, (i, _, w, h) in enumerate(items)
        ):
            continue
        frames = [
            {
                "name": p.name[: -len(SUFFIX)],
                "sheet": p.relative_to(sheets).as_posix(),
                "box": [0, 0, w, h],
                "origin": [0, 0],
            }
            for _, p, w, h in items
        ]
        yield {
            "name": "Texture2D / " + name,
            "fps": 12,
            "loop": None,
            "order": "filename",
            "frames": frames,
        }


def _addressables_root(data):
    aa = data / "StreamingAssets" / "aa"
    for name in ("StandaloneWindows64", "StandaloneLinux64", "StandaloneOSX"):
        candidate = aa / name
        if (candidate / "herodynamic_assets_all.bundle").is_file():
            return candidate
    if aa.is_dir():
        for candidate in sorted(aa.iterdir()):
            if candidate.is_dir() and (candidate / "herodynamic_assets_all.bundle").is_file():
                return candidate
    return aa / "StandaloneWindows64"


def library(data):
    """Resolve collection references by serialized file and object ID together."""
    try:
        import UnityPy
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "The animation importer needs UnityPy. Run uv pip install UnityPy==1.25.4."
        ) from exc

    root = _addressables_root(data)
    with (data / "globalgamemanagers").open("rb") as stream:
        version = re.search(rb"\d+\.\d+\.\d+[a-z]\d+", stream.read(128))
    if version:
        UnityPy.config.FALLBACK_UNITY_VERSION = version[0].decode()
    collections = {}
    sources = [
        *sorted(root.glob("herocollections_*.bundle")),
        root / "herostaticpatch_assets_all.bundle",
    ]
    for source in sources:
        if not source.exists():
            continue
        env = UnityPy.load(str(source))
        for obj in env.objects:
            if obj.type.name != "MonoBehaviour":
                continue
            d = obj.read_typetree()
            if "spriteDefinitions" not in d:
                continue
            collections[(obj.assets_file.name, obj.path_id)] = d

    env = UnityPy.load(str(root / "herodynamic_assets_all.bundle"))
    for obj in env.objects:
        if obj.type.name != "MonoBehaviour":
            continue
        if not any(field.m_Name == "clips" for field in obj.serialized_type.nodes.m_Children):
            continue
        d = obj.read_typetree()
        if not d["clips"] or "frames" not in d["clips"][0]:
            continue
        file = obj.assets_file
        title = file.objects[d["m_GameObject"]["m_PathID"]].peek_name()
        for clip in d["clips"]:
            if (
                "frames" not in clip
                or len(clip["frames"]) < 2
                or clip["wrapMode"] not in (0, 1, 2, 3)
            ):
                continue
            frames = []
            for f in clip["frames"]:
                ref = f["spriteCollection"]
                fid = ref["m_FileID"]
                cab = file.externals[fid - 1].path.split("/")[-1] if fid else file.name
                collection = collections.get((cab, ref["m_PathID"]))
                if not collection or not 0 <= f["spriteId"] < len(collection["spriteDefinitions"]):
                    break
                sprite = collection["spriteDefinitions"][f["spriteId"]]
                atlas = 0 if len(collection["textures"]) == 1 else sprite["materialId"]
                frames.append(
                    (f"{collection['spriteCollectionName']}/atlas{atlas}{SUFFIX}", sprite)
                )
            else:
                yield title, clip, frames


def build_index(data, sheets=SHEETS, target=INDEX):
    clips = list(numbered(sheets / "Texture2D", sheets))
    sizes = {}
    for title, c, frames in library(data):
        if any(not (sheets / path).is_file() for path, _ in frames):
            continue
        specs = []
        for path, sprite in frames:
            if path not in sizes:
                with Image.open(sheets / path) as im:
                    sizes[path] = im.size
            specs.append(frame_info(sprite, path, sizes[path]))
        mode = c["wrapMode"]
        if mode == 3:
            specs += specs[-2:0:-1]
        loop = c["loopStart"] if mode == 1 else None if mode == 2 else 0
        clips.append(
            {
                "name": f"{title} / {c['name']}",
                "fps": c["fps"],
                "loop": loop,
                "order": "tk2d",
                "frames": specs,
            }
        )
    if not sizes:
        raise ValueError("No matching hero sheets. Check the game data and exported originals.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"sizes": sizes, "clips": clips}, indent=2), encoding="utf8")
    return target

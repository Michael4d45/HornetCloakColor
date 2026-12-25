"""Protect the reviewed benchmark from every training stage."""

import json
from hashlib import sha256
from pathlib import Path

from feedback import identity, islands

BENCHMARK = Path(__file__).with_name("benchmark")


class Holdout:
    def __init__(self, folder=BENCHMARK):
        self.folder = folder
        raw = (folder / "cases.json").read_text(encoding="utf8")
        self.version = sha256(raw.encode("utf8")).hexdigest()
        self.sheets = json.loads(raw)
        self.keys = {entry["rgba"] for entry in self.sheets}
        self.paths = {entry["source"] for entry in self.sheets}
        self.sprites = {}
        for sheet in self.sheets:
            for case in sheet["cases"]:
                x, y, end_x, end_y = case["box"]
                key = (end_y - y, end_x - x, case["area"])
                self.sprites.setdefault(key, set()).add(case["sprite"])

    def reserved(self, source, rgba, key):
        # Keep the entire source out, including any nearby frames. Catch
        # renamed copies and identical visible sprites in repacked atlases.
        if key in self.keys or any(source.match(path) for path in self.paths):
            return True
        for roi, island, area in islands(rgba):
            matches = self.sprites.get((*island.shape, area))
            if matches and identity(rgba[roi], island) in matches:
                return True
        return False

    def check_profile(self, profile):
        if self.keys.intersection(json.loads(str(profile["records"]))):
            raise ValueError("Benchmark artwork found in training. Rebuild this profile.")
        if str(profile.get("holdout", "")) != self.version:
            raise ValueError("Rebuild this profile with the current benchmark exclusions.")

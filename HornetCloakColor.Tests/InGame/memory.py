"""Correlate forced collections with recorder frames and list Unity unload reports."""

import argparse
from pathlib import Path
import re


def report(path):
    header, *samples = path.read_text().splitlines()
    frequency = int(header.split("frequency=")[1])
    timing, *intervals = path.with_suffix(".txt").read_text().splitlines()
    if not timing.startswith(f"frequency={frequency} "):
        raise ValueError(f"{path}: mismatched timer frequencies")
    events = []
    for line in path.with_suffix(".events").read_text().splitlines():
        index, rest = line.split(" ", 1)
        scene, gc = rest.rsplit(" ", 1)
        events.append((int(index), scene, int(gc)))
    print(f"{path.name}  total collections={events[-1][2]}")
    for sample in samples:
        kind, frame, ticks, count = sample.split()
        index = int(frame)
        if kind != "gc" or not 1 <= index <= len(intervals):
            raise ValueError(f"{path}: invalid collection sample {sample}")
        scene = next(name for i, name, _ in reversed(events) if i <= index)
        ms = 1000 * int(ticks) / frequency
        frame_ms = 1000 * int(intervals[index - 1]) / frequency
        print(f"  {index:5} {scene}  ForceCollect={ms:.2f} ms  frame={frame_ms:.2f} ms  gc0={count}")


def unloads(player):
    # Unity's plain Player.log has no frame number. Preserve order without guessing
    # which operation belongs to which scene or how much overlapped other work.
    live = "?"
    for line in player.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.search(r"Loaded Objects now: (\d+)", line)
        if match:
            live = match[1]
        if "FindLiveObjects:" in line and "MarkObjects:" in line:
            print(f"  objects={live}  {line.strip()}")
            live = "?"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path, nargs="+")
    parser.add_argument("--player", type=Path, help="Unity Player.log from this launch")
    args = parser.parse_args()
    for path in args.captures:
        report(path)
    if args.player:
        unloads(args.player)

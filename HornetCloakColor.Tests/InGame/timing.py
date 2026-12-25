"""Report recorder hitches relative to active-scene changes and GC observations."""

import argparse
import math
from pathlib import Path


def report(path, threshold, window=None):
    with path.open() as stream:
        frequency = int(stream.readline().split()[0].split("=")[1])
        intervals = [1000 * int(line) / frequency for line in stream]
    ordered = sorted(intervals)
    p99 = ordered[math.ceil(len(ordered) * .99) - 1]
    print(f"{path.name}  frames={len(intervals)}  p99={p99:.2f} ms  max={max(intervals):.2f} ms")
    events = {}
    for line in path.with_suffix(".events").read_text().splitlines():
        index, rest = line.split(" ", 1)
        scene, gc = rest.rsplit(" ", 1)
        events[int(index)] = scene, int(gc)
    scene, gc = events[0]
    entered = None
    elapsed = 0
    for index, ms in enumerate(intervals, 1):
        elapsed += ms
        current, collections = events.get(index, (scene, gc))
        if current != scene:
            previous_entry = entered or 1
            entered = index
            if window:
                first, last = window
                start = index - 1 + first
                stop = index + last
                if start >= previous_entry - 1 and stop <= len(intervals) and not any(
                    index < i <= stop and name != current for i, (name, _) in events.items()
                ):
                    peak = max(intervals[start:stop])
                    print(f"  {current} {first:+}..{last:+} peak={peak:.2f} ms")
                else:
                    print(f"  {current} {first:+}..{last:+} incomplete")
        if ms > threshold or current != scene or collections != gc:
            offset = "" if entered is None else f" +{index - entered} frames"
            print(f"  {index:5} {elapsed / 1000:7.3f}s {ms:7.2f} ms  {current}{offset}  gc0={collections}")
        scene, gc = current, collections


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--threshold", type=float, default=50, help="milliseconds")
    parser.add_argument("--window", type=int, nargs=2, metavar=("FIRST", "LAST"),
                        help="peak between inclusive frame offsets from each scene change")
    args = parser.parse_args()
    if args.window and args.window[0] > args.window[1]:
        parser.error("require FIRST <= LAST")
    for file in args.files:
        report(file, args.threshold, args.window)

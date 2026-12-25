"""Launch the review desk, or train and stage predictions from the command line."""

import argparse
import csv
from pathlib import Path

from model import WORK, discover, profile_path, review, training_paths
from review import comparison_preview, stage
from triage import prepare, resolve


def audit(profile):
    """Rank all distinct training originals by agreement with their current masks."""
    rows = []
    folder = WORK / "audits" / profile.stem
    folder.mkdir(parents=True, exist_ok=True)
    for index, source in enumerate(training_paths(profile), 1):
        print(source)
        result = review(profile, source, use_decisions=False)
        if result.metrics is None or not result.held_out:
            raise ValueError(f"Artwork changed or mask missing at {source}. Rebuild the profile.")
        first = result.tiles[0] if result.tiles else ("", "")
        before = result.baseline or result.metrics
        preview = folder / f"{index:02d}-{source.parent.name}-{source.stem}.png"
        comparison_preview(result).save(preview)
        rows.append(
            (
                result.metrics["soft_iou"],
                source,
                result.metrics["added"],
                result.metrics["removed"],
                *first,
                before["soft_iou"],
                before["added"] - result.metrics["added"],
                result.metrics["removed"] - before["removed"],
                result.unfiltered is not None,
                preview,
                result.coarse is not None,
                result.swirl_count,
                result.errors["edge_mae"],
                result.errors["soft_mae"],
                result.errors["translucent_mae"],
                result.flash_count,
                result.motion_active,
                result.motion_count,
                result.color_checks[0]["score"] if result.color_checks else 0,
                result.color_checks[0]["color"] if result.color_checks else "",
            )
        )
    target = WORK / (profile.stem + ".csv")
    with target.open("w", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            [
                "soft_iou",
                "source",
                "added",
                "removed",
                "first_x",
                "first_y",
                "before_filter_iou",
                "extra_pixels_filtered",
                "matching_pixels_lost",
                "filter_active",
                "preview",
                "edge_model_active",
                "swirls",
                "edge_mae",
                "soft_mae",
                "translucent_mae",
                "flashes",
                "motion_active",
                "motion_sprites",
                "peak_color_score",
                "strongest_color",
            ]
        )
        writer.writerows(sorted(rows))
    print(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    detector = commands.add_parser("train-detector", help="Learn error rankings from earlier masks")
    detector.add_argument(
        "--before", type=Path, action="append", default=[], help="Earlier mask tree, repeatable"
    )
    detector.add_argument(
        "--proposals",
        type=Path,
        action="append",
        default=[],
        help="Held-out predictions in source paths, repeatable",
    )
    scan = commands.add_parser("scan", help="Rank possible errors in saved and predicted masks")
    scan.add_argument("profile")
    scan.add_argument("sheets", type=Path, nargs="+")
    scan.add_argument("--limit", type=int, default=24)
    train = commands.add_parser("train", help="Build or replace a profile")
    train.add_argument("profile")
    train.add_argument("--like", help="Reuse another profile's exact training sheet list")
    train.add_argument(
        "--neural",
        action="store_true",
        help="Train a version-8 Residual U-Net profile (requires PyTorch)",
    )
    train.add_argument(
        "--standalone",
        action="store_true",
        help="With --neural, train a standalone U-Net without an embedded LightGBM base prior",
    )
    train.add_argument(
        "--steps",
        type=int,
        default=1200,
        help="Training steps per fold when --neural is enabled (default: 1200)",
    )
    train.add_argument(
        "--guard-against",
        type=Path,
        help="Require a clean comparison with this benchmark JSON before replacing the profile",
    )
    train.add_argument(
        "sheets",
        nargs="*",
        type=Path,
        help="Default: current membership or all exports for a new profile",
    )
    predict = commands.add_parser("predict", help="Stage predictions without touching masks")
    predict.add_argument("profile")
    predict.add_argument("sheets", nargs="+", type=Path)
    predict.add_argument(
        "--pixels-only", action="store_true", help="Use only the first pixel model"
    )
    predict.add_argument(
        "--no-edges", action="store_true", help="Bypass edge and effect refinement"
    )
    check = commands.add_parser("audit", help="Rank the profile's training sheets for review")
    check.add_argument("profile")
    bench = commands.add_parser("benchmark", help="Score the fixed, reserved sprite set")
    bench.add_argument("profile")
    bench.add_argument("--against", type=Path, help="Compare with a previous benchmark JSON")
    for cmd in (predict, bench):
        cmd.add_argument("--no-motion", action="store_true", help="Bypass motion blur refinement")
    predict.add_argument("--ignore-decisions", action="store_true", help="Skip reviewed exclusions")
    queue = commands.add_parser("triage", help="Prepare numbered per-sprite review pages")
    queue.add_argument("profile")
    queue.add_argument("sheets", nargs="+", type=Path)
    queue.add_argument("--mode", choices=("all", "empty", "translucent", "colors"), default="all")
    queue.add_argument("--limit", type=int, default=24)
    apply = commands.add_parser(
        "resolve", help="Check reviewed decisions or apply them with --write"
    )
    apply.add_argument("manifest", type=Path)
    apply.add_argument("--write", action="store_true")
    index = commands.add_parser(
        "animation-index", help="Read tk2d clip order and timing from a local game data folder"
    )
    index.add_argument("data", type=Path)
    play = commands.add_parser("animate", help="Review mask changes across animation frames")
    play.add_argument("--index", type=Path, help="Alternative clip index JSON")
    play.add_argument("--clip", action="append", default=[], help="Clip name substring, repeatable")
    play.add_argument("--profile", help="Also audit this profile's predictions")
    play.add_argument(
        "--limit",
        type=int,
        help="Limit playback to this many top clips, keeping the full JSON audit",
    )
    args = parser.parse_args()
    if args.command == "train":
        if args.like and args.sheets:
            parser.error("Use either --like or a list of sheets.")
        import safety

        target = profile_path(args.profile)
        template = profile_path(args.like) if args.like else target
        sources = args.sheets or (
            training_paths(template) if args.like or template.exists() else discover()
        )
        if args.standalone and not args.neural:
            parser.error("--standalone requires --neural.")
        try:
            records = safety.train(
                target,
                sources,
                against=args.guard_against,
                use_neural=args.neural,
                standalone=args.standalone,
                steps=args.steps,
            )
        except ValueError as error:
            parser.error(str(error))
        print(f"Saved {args.profile} with {len(records)} unique training sheets")
    elif args.command == "train-detector":
        import detector

        if not args.before and not args.proposals:
            parser.error("Supply --before or --proposals.")
        print(detector.train(args.before, args.proposals))
    elif args.command == "scan":
        import detector

        for source in args.sheets:
            print(detector.scan(profile_path(args.profile), source, args.limit))
    elif args.command == "audit":
        audit(profile_path(args.profile))
    elif args.command == "benchmark":
        from benchmarking import run

        print(
            run(profile_path(args.profile), against=args.against, refine_motion=not args.no_motion)
        )
    elif args.command == "animation-index":
        from animation_index import build_index

        print(build_index(args.data))
    elif args.command == "animate":
        from animation import run
        from animation_index import INDEX

        path = args.index or INDEX
        if not path.exists():
            parser.error("Run animation-index first or supply a clip list with --index.")
        print(
            run(
                path,
                filters=args.clip,
                profile=profile_path(args.profile) if args.profile else None,
                limit=args.limit,
            )
        )
    elif args.command == "resolve":
        print(resolve(args.manifest, write=args.write))
    elif args.command == "triage":
        for source in args.sheets:
            result = review(profile_path(args.profile), source)
            print(prepare(result, mode=args.mode, limit=args.limit))
    elif args.command == "predict":
        for source in args.sheets:
            result = review(
                profile_path(args.profile),
                source,
                filter_regions=not args.pixels_only,
                use_decisions=not args.ignore_decisions,
                refine_motion=not args.no_motion,
                refine_edges=not (args.pixels_only or args.no_edges),
            )
            print(source, result.metrics or "New sheet", stage(result))
    else:
        from ui import launch

        launch()


if __name__ == "__main__":
    main()

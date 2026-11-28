import argparse
from functools import partial
import sys
import time
from pathlib import Path

from .core import Game, LinkResult, discover, link, roots, status, unlink
from .steam import paused, running


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Link existing Battle.net games to Steam.")
    parser.add_argument("--dry-run", action="store_true", help="preview without writing")
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="show scan paths and discovery diagnostics"
    )
    parser.add_argument("--scan-root", action="append", type=Path, help="additional storage root")
    parser.add_argument(
        "--status",
        action="store_true",
        help="show the created shortcuts, their launch scripts and the last launches",
    )
    parser.add_argument(
        "--remove",
        action="store_true",
        help="remove all shortcuts, Proton settings and launch scripts this tool created",
    )
    parser.add_argument(
        "--proton",
        default="",
        metavar="NAME",
        help="save this compatibility tool for the shortcuts, e.g. proton_9 "
        "(default: none, Steam's default is used)",
    )
    parser.add_argument(
        "--launch-delay",
        type=int,
        default=15,
        metavar="SECONDS",
        help="seconds before repeating the launch while Battle.net signs in (default: 15)",
    )
    args = parser.parse_args(argv)
    last_progress = time.monotonic()

    def report(message: str) -> None:
        nonlocal last_progress
        if args.verbose:
            print(message, file=sys.stderr, flush=True)
        elif time.monotonic() - last_progress >= 10:
            print("Still scanning…", file=sys.stderr, flush=True)
            last_progress = time.monotonic()

    try:
        print("Scanning for Steam and Battle.net games…", file=sys.stderr, flush=True)
        steam, games = discover(roots() + (args.scan_root or []), report=report)
        if not steam:
            raise ValueError(
                "No Steam client with user profiles found. Add its storage location with --scan-root PATH."
            )
        if args.status:
            print("\n".join(status(steam)))
            return 0
        if args.remove:
            return remove(steam, dry_run=args.dry_run)
        if not games:
            raise ValueError("Steam was found, but no installed Battle.net games were resolved.")
        print(
            f"Found {len(steam)} Steam installation(s) and {len(games)} Battle.net game(s).",
            flush=True,
        )
        # Validate all plans before asking Steam to close. Read files again after
        # shutdown because Steam flushes its in-memory shortcut state on exit.
        run = partial(
            link,
            steam,
            games,
            launch_delay=args.launch_delay,
            proton=args.proton,
        )
        plans = run(dry_run=True)
        if not plans:
            raise ValueError(
                "No Steam user profiles with writable shortcut configuration locations were found."
            )
        if not args.dry_run and any(p.action != "Unchanged" for p in plans):
            with paused(steam):
                if running():
                    raise ValueError("Steam restarted before the write; retry in Desktop Mode")
                plans = run()
        grouped: dict[Game, list[LinkResult]] = {}
        for plan in plans:
            grouped.setdefault(plan.game, []).append(plan)
        for game, results in grouped.items():
            actions = {p.action for p in results}
            action = next((a for a in ("Add", "Update") if a in actions), "Unchanged")
            if action != "Unchanged" and not args.dry_run:
                action += "d" if action.endswith("e") else "ed"
            protons = sorted({p.proton for p in results if p.proton})
            proton = f" (Proton: {', '.join(protons)})" if protons else ""
            print(f"{action}: {game.name}{proton}")
            for warning in dict.fromkeys(p.warning for p in results if p.warning):
                print(f"  Warning: {warning}", file=sys.stderr)
            if args.verbose:
                for result in results:
                    print(
                        f"  Steam profile {result.profile.name}: {result.action} ({result.profile})"
                    )
        if args.dry_run:
            print("Dry run: no changes made.")
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(f"bnet-deck-link: {error}", file=sys.stderr)
        if not args.verbose:
            print("Run with --dry-run --verbose for discovery diagnostics.", file=sys.stderr)
        return 1


def remove(steam: list[Path], *, dry_run: bool) -> int:
    removed = unlink(steam, dry_run=True)
    if not removed:
        print("Nothing to remove.")
        return 0
    if not dry_run:
        # Steam rewrites its files on exit, so it must be closed while they change.
        with paused(steam):
            if running():
                raise ValueError("Steam restarted before the write; retry in Desktop Mode")
            removed = unlink(steam)
    for item in removed:
        print(f"{'Would remove' if dry_run else 'Removed'}: {item}")
    if dry_run:
        print("Dry run: no changes made.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

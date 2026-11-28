# bnet-deck-link

Lightweight CLI with no third-party runtime dependencies. Run from this checkout:

```sh
./bnet-deck-link
```

Python 3.10+ is used automatically by the executable; there is no need to invoke
Python yourself. To run `bnet-deck-link` from any directory, optionally symlink
the executable into a directory on your `PATH`, for example:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/bnet-deck-link" ~/.local/bin/bnet-deck-link
```

Ensure `~/.local/bin` is on your `PATH`. No administrator access is required.

Use `--status` to show each created shortcut (target, start folder, launch options,
Proton version), whether its scripts exist, and any other `cmd.exe` launchers to compare.
Use `--remove` to delete every shortcut, Proton setting and launch script the tool
created (combine with `--dry-run` to preview; the initial `.bak` backups are kept).
Use `--dry-run` to preview, `-v` / `--verbose` for detailed scan diagnostics,
`--help` for options, and `--scan-root /path` for
additional storage. When changes are needed, the command closes Steam normally,
waits for it to exit, writes shortcuts, and reopens it in its own app session
(not as a child of the terminal, which made the desktop ask to share the screen with it). Dry runs and unchanged
libraries do not restart Steam. Active games or Battle.net block the restart so
playing, authentication and updates are not interrupted. A shutdown timeout
leaves shortcuts untouched. Use Desktop Mode if Game Mode immediately relaunches
Steam.

## How a shortcut launches

Each shortcut runs the Battle.net prefix's own `cmd.exe` through Proton, with
`STEAM_COMPAT_DATA_PATH` pointing at that prefix, so Steam starts it exactly like
your Battle.net shortcut (Steam Linux Runtime, overlay, Game Mode focus, Steam Input).
`cmd.exe` runs a small script written to `C:\` in the prefix, the same
approach as [wow-forever-deck](https://github.com/mariojankovic/wow-forever-deck): it
starts Battle.net with `--exec="launch <code>"`, and repeats that request after 15
seconds, because on a cold start Battle.net is still signing in and only selects the
game. The shortcut starts in Battle.net's own folder and the scripts call
`.\Battle.net.exe`, so Battle.net installed outside the prefix (for example
`~/Battle.net`) works too. Battle.net stays the foreground process, so Steam treats
it as the running game. If the game still waits for Play, raise the delay with
`--launch-delay SECONDS` and run again.

This matches wow-forever-deck's `install.py`: the same shortcut fields,
target, start folder and launch options; the same two scripts in the prefix's `C:\`
(named `bnet-launch-<game>.bat` and `bnet-<game>-delay.bat`, so they never clash with
wow-forever-deck's own); and no Proton setting is saved, so Steam runs the shortcuts
with its default (Proton Stable). `--proton NAME` saves a specific version, like
wow-forever-deck's option. Shortcuts are recognised by their launch options.

## Discovery details

Scans home and user-owned writable mounted storage, follows configured Steam library and prefix
references, and deduplicates symlinks. Default output shows brief progress, a
discovery summary and one result per game, even when linking multiple profiles.
Verbose output includes per-profile results, scan roots,
directory progress, discovered clients and prefixes, and metadata diagnostics.
Large `Data` and `indices` directories beside
`.build.info`, Steam runtimes, `.bak` backups, and common development/browser
caches are skipped. Versioned Battle.net directories remain searchable. Shortcut
executable paths and prefix overrides are followed outside scan roots, including
prefixes with symlinked `drive_c` folders. A launcher installed outside its prefix
is associated through that shortcut's prefix override or existing app-ID prefix
in a Steam library. Windows library paths are ignored by the Linux scanner.
Flatpak runtime/repository trees and Trash are excluded. Use `--scan-root` to include storage
excluded by default. Shortcuts are added to every local Steam user profile
(`userdata/<account id>`) of each Steam client.
Shortcuts are named after the game's install folder. Versions of one game that share
a folder (World of Warcraft's `_retail_`, `_classic_era_`, `_forever_`, …) are named
after their version folder, matched through its `.flavor.info`, e.g. "World of Warcraft
Forever" or "World of Warcraft Retail". Look-alikes with no version folder
get the product code added. Repeated runs preserve managed shortcuts and their IDs, artwork and
settings, and rename them in place if the title changed.
Existing unrelated shortcuts remain untouched. Writes are atomic with an initial
backup of each Steam file. No downloads, services, extra prefixes or administrator access.

Requires an existing, signed-in Battle.net in a Proton prefix. Game discovery reads installed/playable records from the
Agent's `product.db`, resolving custom Windows drives through the prefix's
`dosdevices` mappings. Configuration entries with `InstallPath` and active
`.build.info` metadata are a fallback. Missing paths and unreadable databases
are reported with `--verbose`. A game absent from both sources cannot yet be linked.
The launch scripts never kill Battle.net or interrupt updates. Long updates may
still require pressing Play.

Core functionality is in `bnet_deck_link.core`, separate from the CLI.
Run tests: `python3 -m unittest discover -s tests`. Development checks are
configured in `pyproject.toml`: `ruff check bnet_deck_link tests`,
`ruff format --check bnet_deck_link tests`, and `mypy bnet_deck_link`.
These tools are optional development dependencies, not runtime dependencies.
Licensed under MIT.

Battle.net only accepts launch codes in its own spelling (`WoWF`, not `wowf`), while
`product.db` stores them in lower case, so the tool keeps a short list of spellings
(`LAUNCH_CODES` in `bnet_deck_link/core.py`). Other codes are passed as stored; if a
new game opens Battle.net without starting, add its code there.

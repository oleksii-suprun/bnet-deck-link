# bnet-deck-link

Adds every installed Battle.net game to the Steam library on a Steam Deck (or any
Linux PC), so one press of Play starts Battle.net and goes straight into the game.

It generalises [wow-forever-deck](https://github.com/mariojankovic/wow-forever-deck)
to all Battle.net games: everything that script needs hard-coded (prefix, Battle.net
folder, Steam user, game) is discovered from your existing setup.

## Requirements

- Battle.net installed as a non-Steam game in a Proton prefix (for example with
  NonSteamLaunchers), signed in.
- Python 3.10+ (included in SteamOS). No other dependencies, no administrator access.

## Usage

In Desktop Mode, from a checkout of this repository:

```sh
./bnet-deck-link --dry-run   # preview
./bnet-deck-link             # add or update the shortcuts
```

If changes are needed, Steam is closed normally, the shortcuts are written, and Steam
is started again. A running game or Battle.net blocks this, so nothing is interrupted.

| Option | What it does |
|---|---|
| `--dry-run` | Show what would change without writing anything. |
| `--status` | Show each shortcut this tool created and whether its files exist. |
| `--remove` | Remove every shortcut, Proton setting and launch script this tool created. |
| `--proton NAME` | Save a compatibility tool for the shortcuts, e.g. `proton_experimental`. By default nothing is saved and Steam uses its default. |
| `--launch-delay SECONDS` | Wait before repeating the launch request (default 15). Raise it if the game waits for Play. |
| `--scan-root PATH` | Also scan this location. |
| `-v`, `--verbose` | Show scan and discovery diagnostics. |

To run it from anywhere, link it into a directory on your `PATH`:

```sh
mkdir -p ~/.local/bin
ln -s "$PWD/bnet-deck-link" ~/.local/bin/bnet-deck-link
```

## How a shortcut launches

The shortcut is the same as wow-forever-deck's: Steam runs the Battle.net prefix's
`cmd.exe` through Proton (`STEAM_COMPAT_DATA_PATH` points at the prefix), starting in
Battle.net's folder. `cmd.exe` runs a script written to the prefix's `C:\`:

```bat
@echo off
start "" /min cmd /c C:\bnet-<game>-delay.bat
.\Battle.net.exe --exec="launch <code>" battlenet://<code>
```

On a cold start Battle.net is still signing in when the first request arrives and
only selects the game, so `bnet-<game>-delay.bat` sends it again after the delay.
Battle.net stays the foreground process, so Steam treats it as the running game.

Battle.net only accepts launch codes in its own spelling (`WoWF`, not `wowf`), while
its `product.db` stores them in lower case. Known spellings are listed in
`LAUNCH_CODES` in `bnet_deck_link/discovery.py`; other codes are used as stored. If a
new game opens Battle.net without starting, add its code there.

## What it finds and changes

- **Steam**: installations in your home folder and on user-owned mounted storage,
  plus their library folders. Shortcuts go into every local Steam user profile.
- **Battle.net**: the prefix of each Battle.net shortcut in Steam, including a
  Battle.net installed outside the prefix (for example `~/Battle.net`).
- **Games**: the installed games in Battle.net's `product.db` (with `Battle.net.config`
  as a fallback), resolving custom Windows drives through the prefix.
- **Names**: the game's install folder. Versions sharing a folder are named after their
  version folder, e.g. "World of Warcraft Forever" for `_forever_`; look-alikes
  without one get their product ID added.

Shortcuts are recognised by their launch options and updated in place on later runs,
keeping their ID, artwork and settings. Other shortcuts are never touched. Every
change is validated before anything is written, writes are atomic, and the first
change to a Steam file keeps the original as `<file>.bak`.

## Development

```sh
python3 -m unittest discover -s tests
```

`pyproject.toml` configures optional checks: `ruff check`, `ruff format --check` and
`mypy`. Code layout:

- `bnet_deck_link/discovery.py` – finds Steam, Battle.net prefixes and games (read-only)
- `bnet_deck_link/shortcuts.py` – creates, updates, removes and reports shortcuts
- `bnet_deck_link/steam.py` – closes and restarts Steam around writes
- `bnet_deck_link/vdf.py`, `textvdf.py`, `products.py` – Steam and Battle.net file formats

Licensed under MIT.

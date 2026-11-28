"""Create, update, remove and report the Steam shortcuts for Battle.net games.

Each shortcut follows wow-forever-deck's setup: Steam runs the Battle.net prefix's
cmd.exe through Proton, which runs a launch script in the prefix's C:\\. The script
starts Battle.net with --exec="launch <code>" and repeats that request after a delay,
because on a cold start Battle.net is still signing in and only selects the game.

Every change is planned from a snapshot of the files first and written only when
all games and profiles validate, so a failure never leaves a partial update.
"""

import os
import re
import struct
import tempfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from . import textvdf
from .discovery import Game
from .vdf import Field, decode, encode, fields, shortcut_entries

# A planned file change: (path, content it was planned from, new content or None to delete).
Write = tuple[Path, bytes | None, bytes | None]

# Launch options of the shortcuts this tool creates; recognises them on later runs.
MANAGED = re.compile(r'STEAM_COMPAT_DATA_PATH="([^"]+)" %command% /c C:\\bnet-launch-([A-Za-z0-9_-]+)\.bat')


@dataclass(frozen=True)
class LinkResult:
    game: Game
    profile: Path
    action: Literal["Add", "Update", "Unchanged"]
    # Proton version saved for the shortcut; empty means Steam's default.
    proton: str = ""


# --- Launch scripts and shortcut fields -------------------------------------------


def windows_location(prefix: Path, path: Path) -> str:
    """Path as Wine sees it: C: for the prefix, Z: for the rest of the filesystem."""
    drive_c = prefix / "drive_c"
    if path.is_relative_to(drive_c):
        return "C:\\" + "\\".join(path.relative_to(drive_c).parts)
    return "Z:" + str(path).replace("/", "\\")


def battle_net_client(game: Game) -> Path:
    """Battle.net.exe beside the discovered launcher; it accepts --exec while running."""
    if game.launcher.name.casefold() != "battle.net.exe":
        client = game.launcher.with_name("Battle.net.exe")
        if client.is_file():
            return client
    return game.launcher


def script_paths(prefix: Path, product: str) -> tuple[Path, Path]:
    """Launch and delay scripts in C:\\, named apart from wow-forever-deck's own."""
    drive_c = prefix / "drive_c"
    return drive_c / f"bnet-launch-{product}.bat", drive_c / f"bnet-{product}-delay.bat"


def launch_scripts(game: Game, delay: int) -> dict[Path, bytes]:
    """wow-forever-deck's two batch files for this game.

    The shortcut starts in Battle.net's folder, so Battle.net is called by a relative
    path; this also works when it is installed outside the prefix.
    """
    exe = f".\\{battle_net_client(game).name}"
    if " " in exe:
        exe = f'"{exe}"'
    code = game.launch_code
    launch, delayed = script_paths(game.prefix, game.product)
    lines = {
        delayed: [
            "@echo off",
            f"ping -n {delay + 1} 127.0.0.1 >nul",
            f'{exe} --exec="launch {code}"',
        ],
        launch: [
            "@echo off",
            f'start "" /min cmd /c {windows_location(game.prefix, delayed)}',
            f'{exe} --exec="launch {code}" battlenet://{code}',
        ],
    }
    return {path: ("\r\n".join(text) + "\r\n").encode() for path, text in lines.items()}


def shortcut_values(game: Game) -> dict[str, str]:
    """The text fields that define a game's shortcut; kept in sync on every run."""
    prefix = game.prefix
    cmd = prefix / "drive_c/windows/system32/cmd.exe"
    if prefix.name != "pfx" or not cmd.is_file():
        raise ValueError(f"Not a Proton prefix with cmd.exe: {prefix}")
    folder = battle_net_client(game).parent
    for path in (prefix, folder):
        # These end up in shell-parsed launch options and batch files.
        if any(c in str(path) for c in '"$`\\%'):
            raise ValueError(f"Unsupported character in path: {path}")
    script = windows_location(prefix, script_paths(prefix, game.product)[0])
    return {
        "AppName": game.name,
        "Exe": f'"{cmd}"',
        "StartDir": f'"{folder}/"',
        "ShortcutPath": "",
        "LaunchOptions": f'STEAM_COMPAT_DATA_PATH="{prefix.parent}" %command% /c {script}',
    }


def new_shortcut(appid: int, values: dict[str, str]) -> list[Field]:
    """A complete shortcut entry with wow-forever-deck's fields, values and order."""

    def number(value: int) -> bytes:
        return struct.pack("<I", value)

    text = {key: value.encode() for key, value in values.items()}
    return [
        (2, b"appid", number(appid)),
        (1, b"AppName", text["AppName"]),
        (1, b"Exe", text["Exe"]),
        (1, b"StartDir", text["StartDir"]),
        (1, b"icon", b""),
        (1, b"ShortcutPath", text["ShortcutPath"]),
        (1, b"LaunchOptions", text["LaunchOptions"]),
        (2, b"IsHidden", number(0)),
        (2, b"AllowDesktopConfig", number(1)),
        (2, b"AllowOverlay", number(1)),
        (2, b"OpenVR", number(0)),
        (2, b"Devkit", number(0)),
        (1, b"DevkitGameID", b""),
        (2, b"DevkitOverrideAppID", number(0)),
        (2, b"LastPlayTime", number(0)),
        (1, b"FlatpakAppID", b""),
        (0, b"tags", []),
    ]


def update_shortcut(entry: list[Field], values: dict[str, str]) -> bool:
    """Set the text fields in place, keeping the shortcut's ID, artwork and settings.
    Returns whether anything changed."""
    changed = False
    for key, value in values.items():
        data = value.encode()
        index = next(
            (i for i, (_, k, _) in enumerate(entry) if k.lower() == key.lower().encode()), None
        )
        if index is None:
            entry.append((1, key.encode(), data))
            changed = True
        elif entry[index][2] != data:
            entry[index] = (1, entry[index][1], data)
            changed = True
    return changed


# --- Steam files ------------------------------------------------------------------


def user_profiles(root: Path) -> list[Path]:
    """Every local Steam user profile of an installation (userdata/<account id>)."""
    userdata = root / "userdata"
    if not userdata.is_dir():
        return []
    return sorted(
        p for p in userdata.iterdir() if p.name.isdigit() and int(p.name) != 0 and (p / "config").is_dir()
    )


def appid_of(values: dict[str, Any]) -> str | None:
    """A shortcut's app ID as Steam's config.vdf keys it (unsigned decimal)."""
    appid = values.get("appid")
    return str(appid & 0xFFFFFFFF) if isinstance(appid, int) else None


def managed(values: dict[str, Any]) -> tuple[Path, str] | None:
    """(prefix, product) of a shortcut this tool created, from its launch options."""
    match = MANAGED.search(str(values.get("launchoptions", "")))
    return (Path(match[1]) / "pfx", match[2]) if match else None


def compat_mapping(tree: textvdf.Node) -> textvdf.Node | None:
    """config.vdf's per-app compatibility tool (Proton) settings."""
    return textvdf.path(tree, "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping")


def compat_tools(mapping: textvdf.Node | None) -> dict[str, str]:
    return {
        key: str(dict(value).get("name", ""))
        for key, value in mapping or []
        if isinstance(value, list)
    }


def compat_plan(root: Path, appids: Sequence[str], proton: str) -> tuple[Write | None, set[str], dict[str, str]]:
    """Proton settings for the shortcut app IDs.

    Nothing is saved without --proton, so Steam runs the shortcuts with its default;
    a version saved earlier is kept. With --proton, that version is saved for every
    shortcut. Returns the planned config.vdf write, the changed app IDs and the
    saved tool per app ID (empty: Steam's default).
    """
    path = root / "config/config.vdf"
    if not appids or not path.is_file():
        return None, set(), {}
    original = path.read_bytes()
    tree = textvdf.loads(original.decode("utf-8-sig"))
    mapping = compat_mapping(tree)
    saved = compat_tools(mapping)
    if not proton:
        return None, set(), {appid: saved.get(appid, "") for appid in appids}
    if mapping is None:
        steam = textvdf.path(tree, "InstallConfigStore", "Software", "Valve", "Steam")
        if steam is None:
            raise ValueError(f"Unexpected layout of {path}")
        mapping = []
        steam.append(("CompatToolMapping", mapping))
    changed = {appid for appid in appids if saved.get(appid) != proton}
    for appid in changed:
        mapping[:] = [(k, v) for k, v in mapping if k != appid]
        # First in the block, where wow-forever-deck inserts it.
        mapping.insert(0, (appid, [("name", proton), ("config", ""), ("priority", "250")]))
    tools = dict.fromkeys(appids, proton)
    if not changed:
        return None, changed, tools
    return (path, original, textvdf.dumps(tree).encode()), changed, tools


def atomic_write(path: Path, data: bytes) -> None:
    """Replace a file in one step, so readers never see a partial write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def apply_writes(writes: Sequence[Write]) -> None:
    """Apply planned changes after checking no file changed since it was planned.

    The first change to a Steam .vdf file keeps the original as <name>.vdf.bak.
    """
    for path, original, _ in writes:
        if (path.read_bytes() if path.exists() else None) != original:
            raise ValueError(f"File changed during planning: {path}; retry")
    for path, original, updated in writes:
        if updated is None:
            path.unlink(missing_ok=True)
            continue
        backup = path.with_suffix(path.suffix + ".bak")
        if original is not None and path.suffix == ".vdf" and not backup.exists():
            atomic_write(backup, original)
        atomic_write(path, updated)


# --- Commands ---------------------------------------------------------------------


def link(
    steam: Sequence[Path],
    games: Sequence[Game],
    *,
    dry_run: bool = False,
    launch_delay: int = 15,
    proton: str = "",
) -> list[LinkResult]:
    """Add or update every game's shortcut in every Steam user profile."""
    plans: list[LinkResult] = []
    writes: list[Write] = []
    # A changed launch script means the game needs an update.
    stale: set[Game] = set()
    for game in games:
        for path, data in launch_scripts(game, launch_delay).items():
            current = path.read_bytes() if path.exists() else None
            if current != data:
                writes.append((path, current, data))
                stale.add(game)
    for root in steam:
        appids: dict[int, str] = {}  # plan index -> shortcut app ID
        for profile in user_profiles(root):
            path = profile / "config/shortcuts.vdf"
            snapshot = path.read_bytes() if path.exists() else None
            raw = snapshot if snapshot is not None else encode([(0, b"shortcuts", [])])
            tree = decode(raw)
            entries = shortcut_entries(tree)
            for game in games:
                values = shortcut_values(game)
                existing = next(
                    (e for e in entries if managed(fields(e[2])) == (game.prefix, game.product)),
                    None,
                )
                if existing:
                    changed = update_shortcut(existing[2], values) or game in stale
                    appid = appid_of(fields(existing[2]))
                    if appid:
                        appids[len(plans)] = appid
                    plans.append(LinkResult(game, profile, "Update" if changed else "Unchanged"))
                    continue
                # Steam's own ID for a non-Steam shortcut: crc32(exe + name) | 0x80000000.
                new_id = zlib.crc32((values["Exe"] + game.name).encode()) | 0x80000000
                used = {fields(e[2]).get("appid") for e in entries}
                while new_id in used:
                    new_id = ((new_id + 1) & 0xFFFFFFFF) | 0x80000000
                keys = {k for _, k, _ in entries}
                index = next(i for i in range(len(entries) + 1) if str(i).encode() not in keys)
                entries.append((0, str(index).encode(), new_shortcut(new_id, values)))
                appids[len(plans)] = str(new_id)
                plans.append(LinkResult(game, profile, "Add"))
            updated = encode(tree)
            if updated != raw:
                writes.append((path, snapshot, updated))
        write, changed, tools = compat_plan(root, list(dict.fromkeys(appids.values())), proton)
        if write:
            writes.append(write)
        for i, appid in appids.items():
            action = "Update" if plans[i].action == "Unchanged" and appid in changed else plans[i].action
            plans[i] = replace(plans[i], action=action, proton=tools.get(appid, ""))
    if not dry_run:
        apply_writes(writes)
    return plans


def unlink(steam: Sequence[Path], *, dry_run: bool = False) -> list[str]:
    """Remove everything link() created: shortcuts, their Proton settings and scripts.

    Shortcuts are recognised by their launch options, so games uninstalled since are
    cleaned up too. The initial .bak backups of Steam files are kept.
    """
    removed: list[str] = []
    writes: list[Write] = []
    products: set[tuple[Path, str]] = set()
    for root in steam:
        appids: set[str] = set()
        for profile in user_profiles(root):
            path = profile / "config/shortcuts.vdf"
            if not path.is_file():
                continue
            raw = path.read_bytes()
            tree = decode(raw)
            entries = shortcut_entries(tree)
            kept = []
            for entry in entries:
                values = fields(entry[2])
                owned = managed(values)
                if owned is None:
                    kept.append(entry)
                    continue
                products.add(owned)
                appid = appid_of(values)
                if appid:
                    appids.add(appid)
                removed.append(f"Shortcut {values.get('appname', '?')} (Steam profile {profile.name})")
            if len(kept) != len(entries):
                # Steam numbers shortcuts 0, 1, 2…; keep that after removing entries.
                entries[:] = [(kind, str(i).encode(), value) for i, (kind, _, value) in enumerate(kept)]
                writes.append((path, raw, encode(tree)))
        config = root / "config/config.vdf"
        if appids and config.is_file():
            raw = config.read_bytes()
            tree = textvdf.loads(raw.decode("utf-8-sig"))
            mapping = compat_mapping(tree)
            if mapping is not None and any(k in appids for k, _ in mapping):
                removed.extend(f"Proton setting for shortcut {k}" for k, _ in mapping if k in appids)
                mapping[:] = [(k, v) for k, v in mapping if k not in appids]
                writes.append((config, raw, textvdf.dumps(tree).encode()))
    for prefix, product in sorted(products):
        for script in script_paths(prefix, product):
            if script.is_file():
                writes.append((script, script.read_bytes(), None))
                removed.append(f"Launch script {script}")
    if not dry_run:
        apply_writes(writes)
    return removed


def status(steam: Sequence[Path]) -> list[str]:
    """Human-readable state of every shortcut this tool created."""
    lines: list[str] = []
    for root in steam:
        lines.append(f"Steam: {root}")
        config = root / "config/config.vdf"
        tools: dict[str, str] = {}
        if config.is_file():
            try:
                tools = compat_tools(compat_mapping(textvdf.loads(config.read_text(encoding="utf-8-sig"))))
            except (OSError, ValueError) as error:
                lines.append(f"  Cannot read {config}: {error}")
        for profile in user_profiles(root):
            path = profile / "config/shortcuts.vdf"
            if not path.is_file():
                continue
            for _, _, entry in shortcut_entries(decode(path.read_bytes())):
                values = fields(entry)
                owned = managed(values)
                if owned is None:
                    continue
                prefix, product = owned
                appid = appid_of(values) or "?"
                launch, delayed = script_paths(prefix, product)
                start = Path(str(values.get("startdir", "")).strip('"'))
                lines += [
                    "",
                    f"{values.get('appname', '?')} (Steam profile {profile.name}, app ID {appid})",
                    f"  Target:         {values.get('exe', '')}",
                    f"  Start in:       {values.get('startdir', '')}",
                    f"  Launch options: {values.get('launchoptions', '')}",
                    f"  Proton:         {tools.get(appid) or 'Steam default'}",
                    f"  cmd.exe found:  {(prefix / 'drive_c/windows/system32/cmd.exe').is_file()}",
                    f"  Scripts found:  {launch.is_file()} / {delayed.is_file()}",
                    f"  Battle.net.exe in Start in: {(start / 'Battle.net.exe').is_file()}",
                ]
    return lines

"""Filesystem discovery and shortcut planning; no CLI dependencies."""

import csv
import json
import os
import re
import shlex
import struct
import tempfile
import time
import zlib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from . import textvdf
from .products import installations
from .vdf import Field, decode, encode, fields, shortcut_entries


@dataclass(frozen=True)
class Game:
    prefix: Path
    launcher: Path
    product: str
    name: str
    # Battle.net's product code, as stored in product.db.
    code: str = ""

    @property
    def launch_code(self) -> str:
        """Code for --exec="launch <code>". Battle.net only accepts its own spelling
        (WoWF, not wowf) and product.db stores codes in lower case, so known codes are
        spelled from LAUNCH_CODES; any other code is passed as stored."""
        code = self.code or self.product
        return LAUNCH_CODES.get(code.casefold(), code)


@dataclass(frozen=True)
class LinkResult:
    game: Game
    profile: Path
    action: Literal["Add", "Update", "Unchanged"]
    warning: str = ""
    # Proton version (Steam compatibility tool) the shortcut is set to run with.
    proton: str = ""


# Battle.net's spelling of launch codes. Add a code here when a new game launches
# Battle.net without starting the game.
LAUNCH_CODES = {
    code.casefold(): code
    for code in (
        "WoW", "WoWF", "D3", "Pro", "WTCG", "Hero", "S1", "S2", "W3", "OSI", "Fen",
        "VIPR", "ODIN", "LAZR", "ZEUS", "FORE", "AUKS", "ANBS", "RTRO", "WLBY", "GRY",
    )
}

# Folder earlier versions kept their scripts in; cleaned up when relinking.
SCRIPT_FOLDER = "bnet-deck-link"
# What earlier versions saved for every shortcut; removed so Steam's default applies.
LEGACY_PROTON = "proton_experimental"


def game_name(directory: Path, product: str) -> str:
    """Display name from the install folder, plus the game version's flavor folder.

    Versions of one game share an install folder and each lives in a flavor subfolder
    such as _retail_, _classic_era_ or _forever_, whose .flavor.info names its
    product. The flavor becomes part of the name ("World of Warcraft Forever",
    "World of Warcraft Retail"), so versions are never confused. Nothing about any
    particular game is built in: names come only from the folders on disk.
    """
    flavors = [
        d
        for d in sorted(directory.iterdir())
        if d.is_dir() and len(d.name) > 2 and d.name.startswith("_") and d.name.endswith("_")
    ] if directory.is_dir() else []
    flavor = None
    for folder in flavors:
        try:
            lines = (folder / ".flavor.info").read_text(encoding="utf-8-sig").split()
        except OSError:
            continue
        if any(line.strip().casefold() == product.casefold() for line in lines):
            flavor = folder
            break
    if flavor is None and len(flavors) == 1:
        flavor = flavors[0]
    words = flavor.name.strip("_").split("_") if flavor else []
    if not words:
        return directory.name
    # Abbreviations without vowels (ptr, xptr) are upper-case; words are capitalised.
    label = " ".join(
        w.upper() if not set(w) & set("aeiouy") else w.capitalize() for w in words if w
    )
    return f"{directory.name} {label}"


def ignore_report(message: str) -> None:
    """Default progress callback for callers that do not need diagnostics."""


def scan(
    search_roots: Iterable[Path],
    report: Callable[[str], None] = ignore_report,
    *,
    metadata_only: bool = False,
) -> Iterator[Path]:
    """Walk readable trees once, following links without revisiting inodes."""
    root_paths = tuple(search_roots)
    pending = list(root_paths)
    seen = set()
    count = 0
    last = time.monotonic()
    names = {
        "loginusers.vdf",
        "libraryfolders.vdf",
        "shortcuts.vdf",
        "config.vdf",
        "battle.net.exe",
        "battle.net launcher.exe",
        "battle.net.config",
        "product.db",
    }
    while pending:
        path = Path(pending.pop())
        # Wine drive links can point at the filesystem root. Resolve game paths
        # through these links explicitly, rather than traversing the entire OS.
        if path.name == "dosdevices":
            continue
        try:
            st = path.stat()
            identity = (st.st_dev, st.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            if path.is_dir():
                count += 1
                if time.monotonic() - last >= 2:
                    report(f"Scanning ({count} directories): {path}")
                    last = time.monotonic()
                with os.scandir(path) as stream:
                    entries = list(stream)
                game_data = metadata_only and any(e.name == ".build.info" for e in entries)
                for entry in entries:
                    try:
                        if entry.is_dir():
                            # Battle.net itself has .build.info and versioned
                            # executable subdirectories: never prune the whole tree.
                            asset = game_data and entry.name.casefold() in {"data", "indices"}
                            ignored = entry.name in {
                                ".git",
                                "node_modules",
                                "__pycache__",
                                "shadercache",
                                "htmlcache",
                                "webcache",
                                "Trash",
                            }
                            flatpak_data = path.name == "flatpak" and entry.name in {
                                "runtime",
                                "repo",
                            }
                            archived = ".bak." in entry.name or entry.name.endswith(".bak")
                            runtime = entry.name.startswith(
                                ("SteamLinuxRuntime", "steamlinuxruntime")
                            )
                            if not asset and (
                                not metadata_only
                                or not (ignored or archived or runtime or flatpak_data)
                            ):
                                pending.append(Path(entry.path))
                        elif not metadata_only or entry.name.casefold() in names:
                            # Keep the prefix ancestry when drive_c is a symlink.
                            yield Path(entry.path).absolute()
                    except OSError:
                        continue
            else:
                if not metadata_only or path.name.casefold() in names:
                    yield path.absolute()
        except (OSError, RuntimeError) as error:
            if metadata_only and path in root_paths:
                report(f"Cannot scan {path}: {error}")
            continue


def roots() -> list[Path]:
    result = [Path.home()]
    # Mounted user storage can live anywhere; exclude virtual/system mounts.
    mounts = Path("/proc/self/mountinfo")
    if mounts.exists():
        for line in mounts.read_text().splitlines():
            left, right = line.split(" - ", 1)
            fs = right.split()[0]
            mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), left.split()[4]))
            if fs in {"ext4", "btrfs", "xfs", "exfat", "ntfs", "ntfs3", "fuseblk", "vfat"}:
                try:
                    # SteamOS exposes system subvolumes as separate mounts.
                    # Only auto-scan user-owned writable storage, not /var etc.
                    home = Path.home().resolve()
                    overlaps_home = mount == home or mount in home.parents or home in mount.parents
                    if (
                        not overlaps_home
                        and mount.stat().st_uid == os.getuid()
                        and os.access(mount, os.W_OK)
                    ):
                        result.append(mount)
                except OSError:
                    continue
    for key in ("STEAM_COMPAT_CLIENT_INSTALL_PATH", "STEAM_COMPAT_DATA_PATH"):
        if os.environ.get(key):
            result.append(Path(os.environ[key]))
    return list(dict.fromkeys(p.resolve() for p in result))


def windows_path(prefix: Path, value: str) -> Path:
    value = value.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", value):
        base = prefix / "dosdevices" / (value[0].lower() + ":")
        if not base.exists() and value[0].lower() == "c":
            base = prefix / "drive_c"
        current = base
        for part in value[3:].split("/"):
            if not part or part == ".":
                continue
            if part == "..":
                raise ValueError("Parent traversal in installation metadata")
            if not current.exists():
                current = current / part
                continue
            current = next(
                (p for p in current.iterdir() if p.name.casefold() == part.casefold()),
                current / part,
            )
        return current.resolve()
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"Installation path must be absolute: {value}")
    return path


def discover(
    search_roots: Iterable[Path] | None = None, report: Callable[[str], None] = ignore_report
) -> tuple[list[Path], list[Game]]:
    search_roots = roots() if search_roots is None else list(search_roots)
    report("Looking for Steam and Battle.net metadata…")
    for root in search_roots:
        report(f"Scan root: {root}")
    files = sorted(set(scan(search_roots, report, metadata_only=True)))
    steam = {
        p.parent.parent.resolve()
        for p in files
        if p.name in {"loginusers.vdf", "config.vdf"}
        and p.parent.name == "config"
        and (p.parent.parent / "userdata").is_dir()
    }
    extra, shortcut_launchers = referenced_locations(files, steam, report)
    # Explicit configuration references override broad-scan pruning rules.
    extra = list(dict.fromkeys(p.resolve() for p in extra))
    files = sorted(set(files + list(scan(extra, report, metadata_only=True))))
    report(f"Found {len(steam)} Steam installation(s).")
    for root in sorted(steam):
        report(f"Steam: {root}")
    games = set()
    launchers = dict(shortcut_launchers)
    for launcher_path in files:
        if launcher_path.name.casefold() not in {"battle.net.exe", "battle.net launcher.exe"}:
            continue
        prefix = next((p for p in launcher_path.parents if (p / "drive_c").is_dir()), None)
        if prefix is None:
            if launcher_path not in shortcut_launchers.values():
                report(f"Launcher found without a Wine prefix association: {launcher_path}")
            continue
        # Rebase through the prefix only; resolving the executable can lose
        # the relationship to a drive_c directory stored on another disk.
        canonical = prefix.resolve()
        launcher = canonical / launcher_path.relative_to(prefix)
        prefix = canonical
        previous = launchers.get(prefix)
        if previous is None or (len(launcher.parts), str(launcher)) < (
            len(previous.parts),
            str(previous),
        ):
            launchers[prefix] = launcher
    report(f"Found {len(launchers)} Battle.net prefix(es).")
    if not launchers:
        report(
            "No launcher could be associated with an existing Wine prefix. Check the shortcut association diagnostics above."
        )
    # Prefix paths inferred from symlinked Steam trees must share the same base
    # as metadata paths, without resolving drive_c away from the prefix.
    rebased = []
    for path in files:
        parent = (
            next((p for p in path.parents if (p / "drive_c").is_dir()), None)
            if path.name.casefold() in {"product.db", "battle.net.config"}
            else None
        )
        rebased.append(parent.resolve() / path.relative_to(parent) if parent else path)
    files = sorted(set(rebased))
    for prefix, launcher in sorted(launchers.items()):
        games.update(installed_games(prefix, launcher, files, report))
    report(f"Found {len(games)} installed Battle.net game(s).")
    return sorted(steam), sorted(games, key=lambda g: (str(g.prefix), g.product))


def referenced_locations(
    files: Sequence[Path], steam: Iterable[Path], report: Callable[[str], None]
) -> tuple[list[Path], dict[Path, Path]]:
    # Follow library and shortcut references, including locations outside scan roots.
    extra = []
    libraries = set(steam)
    shortcut_launchers = {}
    for p in files:
        if p.name == "libraryfolders.vdf":
            for value in re.findall(r'"path"\s*"([^"\n]+)"', p.read_text()):
                library = Path(value.replace("\\\\", "\\"))
                if library.is_absolute():
                    libraries.add(library)
                    extra.append(library)
                else:
                    report(f"Ignoring non-Linux Steam library path: {value}")
    for p in files:
        if p.name == "shortcuts.vdf":
            report(f"Reading Steam shortcuts: {p}")
            entries = shortcut_entries(decode(p.read_bytes()))
            for _, _, entry in entries:
                f = fields(entry)
                exe = Path(os.path.expandvars(os.path.expanduser(f.get("exe", "").strip('"'))))
                candidates = []
                if exe.is_absolute():
                    prefix = next(
                        (parent for parent in exe.parents if (parent / "drive_c").is_dir()), None
                    )
                    if prefix:
                        report(f"Shortcut prefix: {prefix}")
                        extra.append(prefix.resolve())
                        candidates.append(prefix)
                overrides = []
                for token in shlex.split(f.get("launchoptions", "")):
                    if token.startswith(("STEAM_COMPAT_DATA_PATH=", "WINEPREFIX=")):
                        target = Path(
                            os.path.expandvars(os.path.expanduser(token.split("=", 1)[1]))
                        )
                        if target.is_absolute():
                            report(f"Shortcut environment prefix: {target}")
                            extra.append(target)
                            overrides.append(
                                target / "pfx" if (target / "pfx/drive_c").is_dir() else target
                            )
                if overrides:
                    candidates = overrides
                elif not candidates and isinstance(f.get("appid"), int):
                    appid = f["appid"] & 0xFFFFFFFF
                    candidates = [
                        library / "steamapps/compatdata" / str(appid) / "pfx"
                        for library in libraries
                    ]
                existing_prefixes = {
                    candidate.resolve()
                    for candidate in candidates
                    if (candidate / "drive_c").is_dir()
                }
                if exe.name.casefold() in {"battle.net.exe", "battle.net launcher.exe"}:
                    if len(existing_prefixes) == 1 and exe.is_file():
                        prefix = next(iter(existing_prefixes))
                        shortcut_launchers[prefix] = exe
                        extra.append(prefix)
                        report(f"Battle.net shortcut association: {exe} -> {prefix}")
                    else:
                        report(
                            f"Cannot associate Battle.net shortcut {exe}: {len(existing_prefixes)} existing prefix candidates; target exists: {exe.is_file()}"
                        )
    return extra, shortcut_launchers


def installed_games(
    prefix: Path, launcher: Path, files: Sequence[Path], report: Callable[[str], None]
) -> set[Game]:
    games: set[Game] = set()
    report(f"Battle.net: {launcher} (prefix: {prefix})")
    databases = [p for p in files if p.name.casefold() == "product.db" and p.is_relative_to(prefix)]
    found: dict[str, str] = {}
    codes: dict[str, str] = {}
    for database in databases:
        try:
            records = installations(database.read_bytes())
            report(f"{database}: {len(records)} installed product record(s)")
            for product, code, location in records:
                directory = windows_path(prefix, location)
                if directory.is_dir() and all(
                    re.fullmatch(r"[A-Za-z0-9_-]+", value) for value in (product, code)
                ):
                    found.setdefault(product, game_name(directory, product))
                    codes.setdefault(product, code)
                else:
                    report(f"Skipping {product}: installation path unavailable: {directory}")
        except (OSError, ValueError) as error:
            report(f"Cannot read {database}: {error}")
    for product, name in found.items():
        # Only spell out the product code when two games would look identical in Steam.
        if list(found.values()).count(name) > 1:
            name = f"{name} ({product})"
        games.add(Game(prefix, launcher, product, name, codes[product]))
    configs = [
        p for p in files if p.name.casefold() == "battle.net.config" and p.is_relative_to(prefix)
    ]
    if not databases:
        report(f"No Agent product.db found in {prefix}; checking configuration fallback.")
    for config in configs:
        try:
            data = json.loads(config.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            report(f"Cannot read {config}: {error}")
            continue
        configured_games = data.get("Games", {}) if isinstance(data, dict) else None
        if not isinstance(configured_games, dict):
            report(f"Cannot read {config}: Games must be an object")
            continue
        for product, info in configured_games.items():
            if any(g.prefix == prefix and g.product == product for g in games):
                continue
            if not isinstance(info, dict) or not re.fullmatch(r"[A-Za-z0-9_-]+", product):
                continue
            configured_location = info.get("InstallPath")
            if not isinstance(configured_location, str) or not configured_location:
                report(f"{config}: {product} has no InstallPath; requires Agent metadata.")
                continue
            directory = windows_path(prefix, configured_location)
            if not directory.is_dir():
                continue
            # Build metadata distinguishes installed products from stale launcher entries.
            build = directory / ".build.info"
            if not build.exists():
                build = directory.parent / ".build.info"
            if not build.exists():
                continue
            with build.open() as stream:
                rows = list(csv.DictReader(stream, delimiter="|"))
            active = [
                r
                for r in rows
                if next((v for k, v in r.items() if k.startswith("Active!")), "1") == "1"
            ]
            if active:
                name = info.get("Name") or game_name(directory, product)
                games.add(Game(prefix, launcher, product, name, product))
    return games


def atomic_write(path: Path, data: bytes) -> None:
    if path.exists() and path.read_bytes() == data:
        return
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


def windows_location(prefix: Path, path: Path) -> str:
    """Path as Wine sees it: C: for the prefix, Z: for the rest of the filesystem."""
    drive_c = prefix / "drive_c"
    if path.is_relative_to(drive_c):
        return "C:\\" + "\\".join(path.relative_to(drive_c).parts)
    return "Z:" + str(path).replace("/", "\\")


def battle_net_client(game: Game) -> Path:
    """Battle.net.exe beside the discovered launcher; it accepts --exec while running."""
    launcher = game.launcher
    if launcher.name.casefold() != "battle.net.exe":
        client = launcher.with_name("Battle.net.exe")
        if client.is_file():
            return client
    return launcher


def script_paths(prefix: Path, product: str) -> tuple[Path, Path]:
    """Launch and delay scripts in C:\\, where wow-forever-deck puts its own; the bnet-
    names keep them apart from wow-forever-deck's launch-wowf.bat / wowf-delay.bat."""
    drive_c = prefix / "drive_c"
    return drive_c / f"bnet-launch-{product}.bat", drive_c / f"bnet-{product}-delay.bat"


def hidden_launcher(prefix: Path, product: str) -> Path:
    """Leftover of the removed --hide-console experiment; deleted when relinking."""
    return prefix / "drive_c" / f"bnet-launch-{product}.vbs"


def legacy_scripts(prefix: Path, product: str) -> list[Path]:
    folder = prefix / "drive_c" / SCRIPT_FOLDER
    names = (f"launch-{product}.bat", f"delay-{product}.bat", f"launch-{product}.log")
    return [folder / name for name in names if (folder / name).is_file()]


def launch_scripts(game: Game, delay: int) -> dict[Path, bytes]:
    """The batch files of a working wow-forever-deck setup, for any Battle.net game.

    The shortcut starts in Battle.net's folder, so Battle.net is called by a relative
    path; this also works when it is installed outside the prefix.
    """
    exe = f".\\{battle_net_client(game).name}"
    if " " in exe:
        exe = f'"{exe}"'
    code = game.launch_code
    command = f'--exec="launch {code}"'
    launch, delayed = script_paths(game.prefix, game.product)
    lines = {
        delayed: [
            "@echo off",
            f"ping -n {delay + 1} 127.0.0.1 >nul",
            f"{exe} {command}",
        ],
        launch: [
            "@echo off",
            f'start "" /min cmd /c {windows_location(game.prefix, delayed)}',
            f"{exe} {command} battlenet://{code}",
        ],
    }
    return {path: ("\r\n".join(text) + "\r\n").encode() for path, text in lines.items()}


def shortcut_values(game: Game) -> dict[str, str]:
    """Steam runs the prefix's cmd.exe through Proton, which runs the launch script."""
    prefix = game.prefix
    cmd = prefix / "drive_c/windows/system32/cmd.exe"
    if prefix.name != "pfx" or not cmd.is_file():
        raise ValueError(f"Not a Proton prefix with cmd.exe: {prefix}")
    folder = battle_net_client(game).parent
    for path in (prefix, folder):
        if any(c in str(path) for c in '"$`\\%'):
            raise ValueError(f"Unsupported character in path: {path}")
    script = windows_location(prefix, script_paths(prefix, game.product)[0])
    return {
        "AppName": game.name,
        "Exe": f'"{cmd}"',
        # Battle.net's folder: the scripts call it by a relative path.
        "StartDir": f'"{folder}/"',
        "ShortcutPath": "",
        "LaunchOptions": f'STEAM_COMPAT_DATA_PATH="{prefix.parent}" %command% /c {script}',
    }


def user_profiles(root: Path) -> list[Path]:
    """Every local Steam user profile of an installation (userdata/<account id>)."""
    userdata = root / "userdata"
    if not userdata.is_dir():
        return []
    return sorted(
        p
        for p in userdata.iterdir()
        if p.name.isdigit() and int(p.name) != 0 and (p / "config").is_dir()
    )


def compat_plan(
    root: Path, shortcuts: dict[str, Game], proton: str = ""
) -> tuple[tuple[Path, bytes | None, bytes] | None, set[str], dict[str, str], str]:
    """Proton setting for each shortcut app ID.

    Without --proton nothing is saved, so Steam runs the shortcut with its default
    (Proton Stable); the proton_experimental earlier versions saved is removed. With
    --proton, that version is saved, like wow-forever-deck's option. Returns the
    planned config.vdf write, the changed app IDs, the tool per app ID (empty: Steam's
    default), and a warning if any.
    """
    path = root / "config/config.vdf"
    if not shortcuts or not path.is_file():
        return None, set(), {}, ""
    original = path.read_bytes()
    tree = textvdf.loads(original.decode("utf-8-sig"))
    steam = textvdf.path(tree, "InstallConfigStore", "Software", "Valve", "Steam")
    if steam is None:
        return None, set(), {}, ""
    mapping = textvdf.child(steam, "CompatToolMapping")
    if mapping is None:
        if not proton:
            return None, set(), {}, ""
        mapping = []
        steam.append(("CompatToolMapping", mapping))

    def tool_of(key: str) -> str:
        entry = textvdf.child(mapping, key)
        return str(dict(entry).get("name", "")) if entry is not None else ""

    tools: dict[str, str] = {}
    changed = set()
    for appid in shortcuts:
        current = tool_of(appid)
        wanted = proton or ("" if current == LEGACY_PROTON else current)
        tools[appid] = wanted
        if wanted == current:
            continue
        mapping[:] = [(k, v) for k, v in mapping if k.casefold() != appid.casefold()]
        if wanted:
            # Inserted first in the block, where wow-forever-deck inserts it.
            mapping.insert(0, (appid, [("name", wanted), ("config", ""), ("priority", "250")]))
        changed.add(appid)
    if not changed:
        return None, changed, tools, ""
    return (path, original, textvdf.dumps(tree).encode()), changed, tools, ""


MANAGED = re.compile(
    r'STEAM_COMPAT_DATA_PATH="([^"]+)" %command% (?:/c )?C:\\'
    r"(?:bnet-launch-|" + re.escape(SCRIPT_FOLDER) + r"\\launch-)([A-Za-z0-9_-]+)\.(?:bat|vbs)"
)


def managed(values: dict[str, Any]) -> tuple[Path, str] | None:
    """(prefix, product) of a shortcut this tool created, recognised by its launch
    options; older versions kept a marker in ShortcutPath instead."""
    marker = values.get("shortcutpath", "")
    if isinstance(marker, str) and marker.startswith("bnet-deck-link:"):
        prefix, product = marker.removeprefix("bnet-deck-link:").rsplit(":", 1)
        return Path(prefix), product
    match = MANAGED.search(str(values.get("launchoptions", "")))
    if match:
        return Path(match[1]) / "pfx", match[2]
    return None


def link(
    steam: Sequence[Path],
    games: Sequence[Game],
    *,
    dry_run: bool = False,
    launch_delay: int = 15,
    proton: str = "",
) -> list[LinkResult]:
    plans: list[LinkResult] = []
    writes: list[tuple[Path, bytes | None, bytes]] = []
    # Launch scripts live in each prefix; a changed script means the game needs an update.
    stale: set[Game] = set()
    for game in games:
        for path, data in launch_scripts(game, launch_delay).items():
            current = path.read_bytes() if path.exists() else None
            if current != data:
                writes.append((path, current, data))
                stale.add(game)
        leftover = hidden_launcher(game.prefix, game.product)
        if leftover.is_file():
            writes.append((leftover, leftover.read_bytes(), None))
            stale.add(game)
        for path in legacy_scripts(game.prefix, game.product):
            writes.append((path, path.read_bytes(), None))
            stale.add(game)
    for root in steam:
        # Plan index -> the shortcut's app ID, to apply Proton mapping results below.
        plan_appids: dict[int, str] = {}
        for profile in user_profiles(root):
            path = profile / "config/shortcuts.vdf"
            snapshot = path.read_bytes() if path.exists() else None
            raw = snapshot if snapshot is not None else encode([(0, b"shortcuts", [])])
            tree = decode(raw)
            entries = shortcut_entries(tree)
            for game in games:
                wanted_values = shortcut_values(game)
                existing = next(
                    (e for e in entries if managed(fields(e[2])) == (game.prefix, game.product)),
                    None,
                )
                if existing:
                    # Update in place so Steam keeps the shortcut's ID, artwork and settings.
                    values = existing[2]
                    changed = False
                    for key, value in wanted_values.items():
                        index = next(
                            (i for i, (_, k, _) in enumerate(values) if k.lower() == key.lower().encode()),
                            None,
                        )
                        if index is None:
                            values.append((1, key.encode(), value.encode()))
                            changed = True
                        elif values[index][2] != value.encode():
                            values[index] = (1, values[index][1], value.encode())
                            changed = True
                    appid = fields(values).get("appid")
                    if isinstance(appid, int):
                        plan_appids[len(plans)] = str(appid & 0xFFFFFFFF)
                    changed = changed or game in stale
                    plans.append(LinkResult(game, profile, "Update" if changed else "Unchanged"))
                    continue
                # Steam's own ID scheme for non-Steam shortcuts.
                appid = zlib.crc32((wanted_values["Exe"] + game.name).encode()) | 0x80000000
                used = {fields(e[2]).get("appid") for e in entries}
                while appid in used:
                    appid = ((appid + 1) & 0xFFFFFFFF) | 0x80000000
                # The same fields, values and order as wow-forever-deck's shortcut.
                text = {k: v.encode() for k, v in wanted_values.items()}

                def number(value: int) -> bytes:
                    return struct.pack("<I", value)

                values: list[Field] = [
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
                index = 0
                keys = {k for _, k, _ in entries}
                while str(index).encode() in keys:
                    index += 1
                entries.append((0, str(index).encode(), values))
                plan_appids[len(plans)] = str(appid)
                plans.append(LinkResult(game, profile, "Add"))
            updated = encode(tree)
            if updated != raw:
                writes.append((path, snapshot, updated))
        write, mapped, tools, warning = compat_plan(
            root, {appid: plans[i].game for i, appid in plan_appids.items()}, proton
        )
        if write:
            writes.append(write)
        # A shortcut whose only change is its Proton mapping still needs a write.
        for i, appid in plan_appids.items():
            if plans[i].action == "Unchanged" and appid in mapped:
                plans[i] = replace(plans[i], action="Update")
            plans[i] = replace(plans[i], proton=tools.get(appid, ""), warning=warning)
    # Validate every profile and game before changing any files.
    if not dry_run:
        apply_writes(writes)
    return plans


def apply_writes(writes: Sequence[tuple[Path, bytes | None, bytes | None]]) -> None:
    """Write (or delete, for None) files planned from a snapshot, after checking none changed."""
    for path, original, _updated in writes:
        current = path.read_bytes() if path.exists() else None
        if current != original:
            raise ValueError(f"File changed during planning: {path}; retry")
    for path, original, updated in writes:
        if updated is None:
            path.unlink(missing_ok=True)
            if path.parent.name == SCRIPT_FOLDER and not any(path.parent.iterdir()):
                path.parent.rmdir()
            continue
        backup = path.with_suffix(path.suffix + ".bak")
        if original is not None and path.suffix == ".vdf" and not backup.exists():
            atomic_write(backup, original)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, updated)


def unlink(steam: Sequence[Path], *, dry_run: bool = False) -> list[str]:
    """Remove everything link() created: shortcuts, their Proton mappings and scripts.

    Managed shortcuts are recognised by their marker, so games that were uninstalled
    since are cleaned up too. Initial .bak backups of Steam files are kept.
    """
    removed: list[str] = []
    writes: list[tuple[Path, bytes | None, bytes | None]] = []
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
                if isinstance(values.get("appid"), int):
                    appids.add(str(values["appid"] & 0xFFFFFFFF))
                removed.append(f"Shortcut {values.get('appname', '?')} (Steam profile {profile.name})")
            if len(kept) != len(entries):
                # Steam numbers shortcuts 0, 1, 2…; keep that after removing entries.
                entries[:] = [(kind, str(i).encode(), value) for i, (kind, _, value) in enumerate(kept)]
                writes.append((path, raw, encode(tree)))
        config = root / "config/config.vdf"
        if appids and config.is_file():
            raw = config.read_bytes()
            tree = textvdf.loads(raw.decode("utf-8-sig"))
            mapping = textvdf.path(
                tree, "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping"
            )
            if mapping is not None:
                kept_mapping = [(k, v) for k, v in mapping if k not in appids]
                if len(kept_mapping) != len(mapping):
                    removed.extend(
                        f"Proton setting for shortcut {k}" for k, _ in mapping if k in appids
                    )
                    mapping[:] = kept_mapping
                    writes.append((config, raw, textvdf.dumps(tree).encode()))
    for prefix, product in sorted(products):
        for script in [
            *script_paths(prefix, product),
            hidden_launcher(prefix, product),
            *legacy_scripts(prefix, product),
        ]:
            if script.is_file():
                writes.append((script, script.read_bytes(), None))
                removed.append(f"Launch script {script}")
    if not dry_run:
        apply_writes(writes)
    return removed


def status(steam: Sequence[Path]) -> list[str]:
    """Human-readable state of every managed shortcut, for checking on the device."""
    lines: list[str] = []
    for root in steam:
        tools: dict[str, str] = {}
        config = root / "config/config.vdf"
        try:
            tree = textvdf.loads(config.read_text(encoding="utf-8-sig"))
            mapping = textvdf.path(
                tree, "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping"
            )
            for key, value in mapping or []:
                if isinstance(value, list):
                    tools[key] = str(dict(value).get("name", ""))
        except (OSError, ValueError) as error:
            lines.append(f"Cannot read {config}: {error}")
        lines.append(f"Steam: {root}")
        saved = ", ".join(f"{k}={v}" for k, v in tools.items())
        lines.append(f"  Saved Proton settings: {saved or 'none'}")
        for profile in user_profiles(root):
            path = profile / "config/shortcuts.vdf"
            if not path.is_file():
                continue
            for _, _, entry in shortcut_entries(decode(path.read_bytes())):
                values = fields(entry)
                owned = managed(values)
                if owned is None:
                    # Also show hand-made cmd.exe launchers (e.g. wow-forever-deck), so
                    # a working setup can be compared with the generated one.
                    exe = str(values.get("exe", "")).strip('"').replace("\\", "/").casefold()
                    if exe.endswith("windows/system32/cmd.exe"):
                        lines += other_launcher(values, profile, tools, root)
                    continue
                prefix, product = owned
                appid = str(values.get("appid", 0) & 0xFFFFFFFF) if isinstance(values.get("appid"), int) else "?"
                launch, delayed = script_paths(prefix, product)
                start = str(values.get("startdir", "")).strip('"')
                lines += [
                    "",
                    f"{values.get('appname', '?')} (Steam profile {profile.name}, app ID {appid})",
                    f"  Target:         {values.get('exe', '')}",
                    f"  Start in:       {values.get('startdir', '')}",
                    f"  Launch options: {values.get('launchoptions', '')}",
                    f"  Proton:         {tools.get(appid) or 'Steam default'}",
                    f"  Target found:   {Path(str(values.get('exe', '')).strip(chr(34))).is_file()}",
                    f"  Scripts found:  {launch.is_file()} / {delayed.is_file()}",
                    f"  Battle.net.exe in Start in: {(Path(start) / 'Battle.net.exe').is_file()}",
                    *id_checks(values, root),
                ]
    return lines


def id_checks(values: dict[str, Any], root: Path) -> list[str]:
    """Whether Steam's own ID for a shortcut matches the stored one, and whether Steam
    created a separate prefix for it (meaning the launch options' prefix was not used)."""
    stored = values.get("appid")
    stored = stored & 0xFFFFFFFF if isinstance(stored, int) else None
    exe, name = str(values.get("exe", "")), str(values.get("appname", ""))
    computed = zlib.crc32((exe + name).encode()) | 0x80000000
    own = [
        library / "steamapps/compatdata" / str(appid)
        for library in (root,)
        for appid in {stored, computed}
        if appid is not None
    ]
    made = [str(p) for p in own if (p / "pfx").is_dir()]
    return [
        f"  App ID stored / from target+name: {stored} / {computed}",
        f"  Separate prefix for this app ID: {', '.join(made) if made else 'none'}",
    ]


def other_launcher(
    values: dict[str, Any], profile: Path, tools: dict[str, str], root: Path
) -> list[str]:
    """A cmd.exe shortcut this tool did not create, with the batch files it runs."""
    appid = str(values["appid"] & 0xFFFFFFFF) if isinstance(values.get("appid"), int) else "?"
    options = str(values.get("launchoptions", ""))
    lines = [
        "",
        f"Other launcher: {values.get('appname', '?')} (Steam profile {profile.name}, app ID {appid})",
        f"  Target:         {values.get('exe', '')}",
        f"  Start in:       {values.get('startdir', '')}",
        f"  Launch options: {options}",
        f"  Proton:         {tools.get(appid) or 'Steam default'}",
        *id_checks(values, root),
    ]
    data = re.search(r'STEAM_COMPAT_DATA_PATH=(?:"([^"]+)"|(\S+))', options)
    if not data:
        return lines
    drive_c = Path(data.group(1) or data.group(2)) / "pfx/drive_c"
    scripts = [m for m in re.findall(r"[A-Za-z]:\\[^\s\"]+\.bat", options)]
    seen: set[Path] = set()
    while scripts:
        script = scripts.pop(0)
        if not script.upper().startswith("C:\\"):
            continue
        path = drive_c.joinpath(*script[3:].split("\\"))
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        text = path.read_text(errors="replace")
        lines.append(f"  {script}:")
        lines += [f"    {line}" for line in text.splitlines()]
        # Follow batch files it starts, such as the delayed relaunch.
        scripts += re.findall(r"[A-Za-z]:\\[^\s\"]+\.bat", text)
    return lines


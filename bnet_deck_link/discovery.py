"""Find Steam installations, Battle.net prefixes and the games installed in them.

Read-only: nothing here writes to disk.
"""

import csv
import json
import os
import re
import shlex
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from .products import installations
from .vdf import decode, fields, shortcut_entries

Report = Callable[[str], None]

LAUNCHER_NAMES = {"battle.net.exe", "battle.net launcher.exe"}
# Files discovery reads; everything else is skipped while scanning.
METADATA_NAMES = {
    "loginusers.vdf",
    "libraryfolders.vdf",
    "shortcuts.vdf",
    "config.vdf",
    "battle.net.config",
    "product.db",
    *LAUNCHER_NAMES,
}
# Directories that never contain Steam or Battle.net metadata.
SKIPPED_DIRECTORIES = {
    ".git",
    "node_modules",
    "__pycache__",
    "shadercache",
    "htmlcache",
    "webcache",
    "Trash",
}
PRODUCT_ID = re.compile(r"[A-Za-z0-9_-]+")

# Battle.net only accepts launch codes in its own spelling (WoWF, not wowf), while
# product.db stores them in lower case. Add a code here when a new game opens
# Battle.net without starting.
LAUNCH_CODES = {
    code.casefold(): code
    for code in (
        "WoW", "WoWF", "D3", "Pro", "WTCG", "Hero", "S1", "S2", "W3", "OSI", "Fen",
        "VIPR", "ODIN", "LAZR", "ZEUS", "FORE", "AUKS", "ANBS", "RTRO", "WLBY", "GRY",
    )
}  # fmt: skip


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
        """Code for --exec="launch <code>", in Battle.net's spelling when known."""
        code = self.code or self.product
        return LAUNCH_CODES.get(code.casefold(), code)


def ignore(message: str) -> None:
    """Report callback for callers that do not need diagnostics."""


def scan(search_roots: Iterable[Path], report: Report = ignore) -> Iterator[Path]:
    """Yield Steam and Battle.net metadata files below the roots.

    Each directory is visited once even through symlinks. Wine drive links (which
    can point at /), game asset folders, Steam runtimes, backups and caches are
    skipped.
    """
    root_paths = tuple(search_roots)
    pending = list(root_paths)
    seen = set()
    count = 0
    last = time.monotonic()
    while pending:
        path = Path(pending.pop())
        if path.name == "dosdevices":
            continue
        try:
            st = path.stat()
            identity = (st.st_dev, st.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
            if not path.is_dir():
                if path.name.casefold() in METADATA_NAMES:
                    yield path.absolute()
                continue
            count += 1
            if time.monotonic() - last >= 2:
                report(f"Scanning ({count} directories): {path}")
                last = time.monotonic()
            with os.scandir(path) as stream:
                entries = list(stream)
            # Game installs carry .build.info; their Data/indices trees are huge.
            game_data = any(e.name == ".build.info" for e in entries)
            for entry in entries:
                try:
                    if entry.is_dir():
                        name = entry.name
                        if (
                            (game_data and name.casefold() in {"data", "indices"})
                            or name in SKIPPED_DIRECTORIES
                            or (path.name == "flatpak" and name in {"runtime", "repo"})
                            or ".bak." in name
                            or name.endswith(".bak")
                            or name.startswith(("SteamLinuxRuntime", "steamlinuxruntime"))
                        ):
                            continue
                        pending.append(Path(entry.path))
                    elif entry.name.casefold() in METADATA_NAMES:
                        # Keep the prefix ancestry when drive_c is a symlink.
                        yield Path(entry.path).absolute()
                except OSError:
                    continue
        except (OSError, RuntimeError) as error:
            if path in root_paths:
                report(f"Cannot scan {path}: {error}")


def roots() -> list[Path]:
    """Home, user-owned writable mounted storage (e.g. an SD card) and Steam's paths."""
    result = [Path.home()]
    home = Path.home().resolve()
    mounts = Path("/proc/self/mountinfo")
    if mounts.exists():
        for line in mounts.read_text().splitlines():
            left, right = line.split(" - ", 1)
            filesystem = right.split()[0]
            mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), left.split()[4]))
            if filesystem not in {"ext4", "btrfs", "xfs", "exfat", "ntfs", "ntfs3", "fuseblk", "vfat"}:
                continue
            # SteamOS exposes system subvolumes as separate mounts; skip those.
            if mount == home or mount in home.parents or home in mount.parents:
                continue
            try:
                if mount.stat().st_uid == os.getuid() and os.access(mount, os.W_OK):
                    result.append(mount)
            except OSError:
                continue
    for key in ("STEAM_COMPAT_CLIENT_INSTALL_PATH", "STEAM_COMPAT_DATA_PATH"):
        if os.environ.get(key):
            result.append(Path(os.environ[key]))
    return list(dict.fromkeys(p.resolve() for p in result))


def windows_path(prefix: Path, value: str) -> Path:
    """Resolve a Windows path from Battle.net metadata inside a Wine prefix."""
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
            # Windows paths are case-insensitive; Linux ones are not.
            current = next(
                (p for p in current.iterdir() if p.name.casefold() == part.casefold()),
                current / part,
            )
        return current.resolve()
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"Installation path must be absolute: {value}")
    return path


def prefix_of(path: Path) -> Path | None:
    """Nearest ancestor that is a Wine prefix (contains drive_c)."""
    return next((p for p in path.parents if (p / "drive_c").is_dir()), None)


def discover(
    search_roots: Iterable[Path] | None = None, report: Report = ignore
) -> tuple[list[Path], list[Game]]:
    """Steam installations and the Battle.net games installed next to them."""
    search_roots = roots() if search_roots is None else list(search_roots)
    report("Looking for Steam and Battle.net metadata…")
    for root in search_roots:
        report(f"Scan root: {root}")
    files = sorted(set(scan(search_roots, report)))
    steam = {
        p.parent.parent.resolve()
        for p in files
        if p.name in {"loginusers.vdf", "config.vdf"}
        and p.parent.name == "config"
        and (p.parent.parent / "userdata").is_dir()
    }
    extra, launchers = referenced_locations(files, steam, report)
    # Locations referenced by Steam's configuration are scanned even when skipped above.
    extra = list(dict.fromkeys(p.resolve() for p in extra))
    files = sorted(set(files + list(scan(extra, report))))
    report(f"Found {len(steam)} Steam installation(s).")
    for root in sorted(steam):
        report(f"Steam: {root}")

    for launcher_path in files:
        if launcher_path.name.casefold() not in LAUNCHER_NAMES:
            continue
        prefix = prefix_of(launcher_path)
        if prefix is None:
            if launcher_path not in launchers.values():
                report(f"Launcher found without a Wine prefix association: {launcher_path}")
            continue
        # Rebase through the prefix only; resolving the executable can lose the
        # relationship to a drive_c directory stored on another disk.
        canonical = prefix.resolve()
        launcher = canonical / launcher_path.relative_to(prefix)
        previous = launchers.get(canonical)
        # Prefer the shallowest launcher (the install root over versioned folders).
        if previous is None or (len(launcher.parts), str(launcher)) < (
            len(previous.parts),
            str(previous),
        ):
            launchers[canonical] = launcher
    report(f"Found {len(launchers)} Battle.net prefix(es).")
    if not launchers:
        report(
            "No launcher could be associated with an existing Wine prefix. "
            "Check the shortcut association diagnostics above."
        )

    # Metadata paths found through symlinks must share the prefix's canonical base.
    rebased = []
    for path in files:
        parent = prefix_of(path) if path.name.casefold() in {"product.db", "battle.net.config"} else None
        rebased.append(parent.resolve() / path.relative_to(parent) if parent else path)
    files = sorted(set(rebased))

    games: set[Game] = set()
    for prefix, launcher in sorted(launchers.items()):
        games.update(installed_games(prefix, launcher, files, report))
    report(f"Found {len(games)} installed Battle.net game(s).")
    return sorted(steam), sorted(games, key=lambda g: (str(g.prefix), g.product))


def referenced_locations(
    files: Sequence[Path], steam: Iterable[Path], report: Report
) -> tuple[list[Path], dict[Path, Path]]:
    """Follow Steam library folders and Battle.net shortcuts to their prefixes.

    Returns extra locations to scan and, per prefix, the Battle.net launcher its
    Steam shortcut points to (which may live outside the prefix).
    """
    extra = []
    libraries = set(steam)
    launchers = {}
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
        if p.name != "shortcuts.vdf":
            continue
        report(f"Reading Steam shortcuts: {p}")
        for _, _, entry in shortcut_entries(decode(p.read_bytes())):
            values = fields(entry)
            exe = Path(os.path.expandvars(os.path.expanduser(values.get("exe", "").strip('"'))))
            candidates = []
            if exe.is_absolute():
                prefix = prefix_of(exe)
                if prefix:
                    report(f"Shortcut prefix: {prefix}")
                    extra.append(prefix.resolve())
                    candidates.append(prefix)
            overrides = []
            for token in shlex.split(values.get("launchoptions", "")):
                if token.startswith(("STEAM_COMPAT_DATA_PATH=", "WINEPREFIX=")):
                    target = Path(os.path.expandvars(os.path.expanduser(token.split("=", 1)[1])))
                    if target.is_absolute():
                        report(f"Shortcut environment prefix: {target}")
                        extra.append(target)
                        overrides.append(target / "pfx" if (target / "pfx/drive_c").is_dir() else target)
            if overrides:
                candidates = overrides
            elif not candidates and isinstance(values.get("appid"), int):
                # Steam keeps a shortcut's Proton prefix in compatdata/<app ID>.
                appid = values["appid"] & 0xFFFFFFFF
                candidates = [
                    library / "steamapps/compatdata" / str(appid) / "pfx" for library in libraries
                ]
            if exe.name.casefold() not in LAUNCHER_NAMES:
                continue
            prefixes = {c.resolve() for c in candidates if (c / "drive_c").is_dir()}
            if len(prefixes) == 1 and exe.is_file():
                prefix = prefixes.pop()
                launchers[prefix] = exe
                extra.append(prefix)
                report(f"Battle.net shortcut association: {exe} -> {prefix}")
            else:
                report(
                    f"Cannot associate Battle.net shortcut {exe}: {len(prefixes)} existing "
                    f"prefix candidates; target exists: {exe.is_file()}"
                )
    return extra, launchers


def game_name(directory: Path, product: str) -> str:
    """Display name from the install folder, plus the game version's flavor folder.

    Versions of one game share an install folder and each lives in a flavor subfolder
    such as _retail_, _classic_era_ or _forever_, whose .flavor.info names its
    product: "World of Warcraft Forever", "World of Warcraft Classic Era". Names come
    only from the folders on disk.
    """
    flavors = (
        [
            d
            for d in sorted(directory.iterdir())
            if d.is_dir() and len(d.name) > 2 and d.name.startswith("_") and d.name.endswith("_")
        ]
        if directory.is_dir()
        else []
    )
    flavor = None
    for folder in flavors:
        try:
            words = (folder / ".flavor.info").read_text(encoding="utf-8-sig").split()
        except OSError:
            continue
        if any(word.casefold() == product.casefold() for word in words):
            flavor = folder
            break
    if flavor is None and len(flavors) == 1:
        flavor = flavors[0]
    words = [w for w in flavor.name.strip("_").split("_") if w] if flavor else []
    if not words:
        return directory.name
    # Abbreviations without vowels (ptr, xptr) are upper-case; words are capitalised.
    label = " ".join(w.upper() if not set(w) & set("aeiouy") else w.capitalize() for w in words)
    return f"{directory.name} {label}"


def installed_games(
    prefix: Path, launcher: Path, files: Sequence[Path], report: Report
) -> set[Game]:
    """Games installed in a prefix, from the Agent's product.db.

    Battle.net.config entries with active .build.info metadata are a fallback for
    games product.db does not list.
    """
    report(f"Battle.net: {launcher} (prefix: {prefix})")
    databases = [p for p in files if p.name.casefold() == "product.db" and p.is_relative_to(prefix)]
    names: dict[str, str] = {}
    codes: dict[str, str] = {}
    for database in databases:
        try:
            records = installations(database.read_bytes())
        except (OSError, ValueError) as error:
            report(f"Cannot read {database}: {error}")
            continue
        report(f"{database}: {len(records)} installed product record(s)")
        for product, code, location in records:
            try:
                directory = windows_path(prefix, location)
            except ValueError as error:
                report(f"Skipping {product}: {error}")
                continue
            if directory.is_dir() and PRODUCT_ID.fullmatch(product) and PRODUCT_ID.fullmatch(code):
                names.setdefault(product, game_name(directory, product))
                codes.setdefault(product, code)
            else:
                report(f"Skipping {product}: installation path unavailable: {directory}")
    games = set()
    for product, name in names.items():
        # Only spell out the product ID when two games would look identical in Steam.
        if list(names.values()).count(name) > 1:
            name = f"{name} ({product})"
        games.add(Game(prefix, launcher, product, name, codes[product]))

    if not databases:
        report(f"No Agent product.db found in {prefix}; checking configuration fallback.")
    configs = [p for p in files if p.name.casefold() == "battle.net.config" and p.is_relative_to(prefix)]
    for config in configs:
        try:
            data = json.loads(config.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            report(f"Cannot read {config}: {error}")
            continue
        configured = data.get("Games") if isinstance(data, dict) else None
        if not isinstance(configured, dict):
            report(f"Cannot read {config}: Games must be an object")
            continue
        for product, info in configured.items():
            if product in names or not isinstance(info, dict) or not PRODUCT_ID.fullmatch(product):
                continue
            location = info.get("InstallPath")
            if not isinstance(location, str) or not location:
                report(f"{config}: {product} has no InstallPath; requires Agent metadata.")
                continue
            try:
                directory = windows_path(prefix, location)
            except ValueError as error:
                report(f"Skipping {product}: {error}")
                continue
            if directory.is_dir() and active_build(directory):
                name = info.get("Name") or game_name(directory, product)
                games.add(Game(prefix, launcher, product, name, product))
    return games


def active_build(directory: Path) -> bool:
    """Whether .build.info (in the folder or its parent) lists an active build; this
    tells installed games apart from stale Battle.net.config entries."""
    for build in (directory / ".build.info", directory.parent / ".build.info"):
        if build.is_file():
            with build.open() as stream:
                rows = list(csv.DictReader(stream, delimiter="|"))
            return any(
                next((v for k, v in row.items() if k.startswith("Active!")), "1") == "1"
                for row in rows
            )
    return False

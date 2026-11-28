"""Graceful Steam restart around shortcut writes."""

import configparser
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path


def processes() -> Iterator[tuple[Path, str]]:
    for process in Path("/proc").glob("[0-9]*"):
        try:
            if process.stat().st_uid == os.getuid():
                yield process, process.joinpath("comm").read_text().strip()
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue


def running() -> bool:
    return any(name == "steam" for _, name in processes())


def busy() -> bool:
    for process, name in processes():
        if name.lower() in {"battle.net.exe", "agent.exe", "battle.net", "agent"}:
            return True
        try:
            environment = process.joinpath("environ").read_bytes().split(b"\0")
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if any(
            value.startswith((b"SteamGameId=", b"SteamAppId="))
            and value.split(b"=", 1)[1] not in {b"", b"0"}
            for value in environment
        ):
            return True
    return False


def command(installations: Sequence[Path]) -> list[str]:
    # Flatpak Steam must be controlled through its host-side launcher.
    for process, name in processes():
        if name == "steam":
            info = process / "root/.flatpak-info"
            if info.is_file():
                config = configparser.ConfigParser()
                config.read(info)
                return ["flatpak", "run", config["Application"]["name"]]
    executable = shutil.which("steam")
    if executable:
        return [executable]
    for root in installations:
        script = root / "steam.sh"
        if script.is_file() and os.access(script, os.X_OK):
            return [str(script)]
    raise ValueError("Cannot locate the Steam launcher for automatic restart")


@contextmanager
def paused(installations: Sequence[Path]) -> Iterator[None]:
    if not running():
        yield
        return
    if busy():
        raise ValueError(
            "A game or Battle.net is running. Finish playing or updating before linking; --dry-run is available."
        )
    launcher = command(installations)
    print("Closing Steam normally to update its library…", flush=True)
    subprocess.Popen(launcher + ["-shutdown"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + 60
    while running():
        if time.monotonic() >= deadline:
            raise ValueError(
                "Steam did not close within 60 seconds; no shortcuts were written. Close Steam and retry."
            )
        time.sleep(0.5)
    try:
        yield
    finally:
        # Game Mode may already have restarted Steam on its own.
        if not running():
            print("Reopening Steam…", flush=True)
            reopen(launcher)


def reopen(launcher: list[str]) -> None:
    """Start Steam detached from this terminal, as the desktop would.

    Started as a plain child process, Steam stays in the terminal's app session, so
    the desktop attributes Steam's screen-capture request to the terminal and asks
    to share the screen with it. A transient app scope named after Steam's desktop
    entry makes the desktop recognise Steam itself.
    """
    flatpak = launcher[:2] == ["flatpak", "run"]
    if not flatpak and shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR"):
        unit = f"app-steam-{secrets.token_hex(4)}.scope"
        scoped = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}", "--"]
        process = detached(scoped + launcher)
        try:
            # systemd-run fails at once if the session refuses the scope; otherwise it
            # becomes Steam itself and keeps running.
            if process.wait(timeout=3) != 0:
                detached(launcher)
        except subprocess.TimeoutExpired:
            pass
        return
    detached(launcher)


def detached(command: list[str]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

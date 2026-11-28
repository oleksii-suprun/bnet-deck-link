import json
import struct
import tempfile
import unittest
from pathlib import Path

from bnet_deck_link import textvdf
from bnet_deck_link.core import (
    Game,
    discover,
    installed_games,
    link,
    scan,
    status,
    unlink,
    windows_location,
)
from bnet_deck_link.products import installations
from bnet_deck_link.vdf import decode, encode, fields, shortcut_entries


def varint(value):
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def field(number, value):
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    if isinstance(value, str):
        value = value.encode()
    return varint((number << 3) | 2) + varint(len(value)) + value


STEAM_CONFIG = """"InstallConfigStore"
{{
	"Software" {{ "Valve" {{ "Steam" {{
		"AutoUpdateWindowEnabled" "0"
		"CompatToolMapping" {{ {mapping} }}
	}} }} }}
}}
"""


def product(uid, path, installed=1):
    state = field(1, field(1, installed))
    return field(1, field(1, uid) + field(2, uid) + field(3, field(1, path)) + field(4, state))


class Integration(unittest.TestCase):
    def test_external_launcher_uses_shortcut_prefix(self):
        for override in (True, False):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                steam = root / "Steam"
                (steam / "config").mkdir(parents=True)
                (steam / "config/loginusers.vdf").touch()
                (steam / "config/libraryfolders.vdf").write_text(
                    '"path" "S:\\\\"\n"path" "Z:\\\\home\\\\deck"'
                )
                profile = steam / "userdata/123/config"
                profile.mkdir(parents=True)
                compat = (
                    root / "Shared prefix"
                    if override
                    else steam / "steamapps/compatdata/2147483650"
                )
                prefix = compat / "pfx"
                (prefix / "drive_c/Example").mkdir(parents=True)
                (prefix / "drive_c/product.db").write_bytes(product("example", "C:\\Example"))
                launcher = root / "Battle.net/Battle.net Launcher.exe"
                launcher.parent.mkdir()
                launcher.touch()
                options = f'STEAM_COMPAT_DATA_PATH="{compat}" %command%' if override else ""
                entries = [
                    (1, b"Exe", f'"{launcher}"'.encode()),
                    (2, b"appid", struct.pack("<I", 2147483650)),
                    (1, b"LaunchOptions", options.encode()),
                ]
                (profile / "shortcuts.vdf").write_bytes(
                    encode([(0, b"shortcuts", [(0, b"0", entries)])])
                )
                messages = []
                _, games = discover([steam], messages.append)
                self.assertEqual(len(games), 1)
                self.assertEqual(games[0].prefix, prefix)
                self.assertEqual(games[0].launcher, launcher)
                self.assertTrue(any("Ignoring non-Linux" in m for m in messages))
                self.assertFalse(any("Cannot scan" in m for m in messages))

    def test_flatpak_runtime_and_trash_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("flatpak/runtime", "flatpak/repo", "Trash/files"):
                directory = root / name
                directory.mkdir(parents=True)
                (directory / "Battle.net.exe").touch()
            self.assertEqual(list(scan([root], metadata_only=True)), [])

    def test_versioned_launcher_and_external_drive_from_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "client"
            (steam / "config").mkdir(parents=True)
            (steam / "config/loginusers.vdf").touch()
            profile = steam / "userdata/123/config"
            profile.mkdir(parents=True)
            prefix = base / "custom-prefix/pfx"
            prefix.mkdir(parents=True)
            drive = base / "external-drive"
            drive.mkdir()
            (prefix / "drive_c").symlink_to(drive)
            install = drive / "Custom Battle.net"
            version = install / "Battle.net.99999"
            version.mkdir(parents=True)
            (install / ".build.info").touch()
            (version / "Battle.net.exe").touch()
            (drive / "Example").mkdir()
            (drive / "product.db").write_bytes(product("example", "C:\\Example"))
            exe = prefix / "drive_c/Custom Battle.net/Battle.net.99999/Battle.net.exe"
            tree = [(0, b"shortcuts", [(0, b"0", [(1, b"Exe", f'"{exe}"'.encode())])])]
            (profile / "shortcuts.vdf").write_bytes(encode(tree))
            messages = []
            found, games = discover([steam], messages.append)
            self.assertEqual(found, [steam])
            self.assertEqual(len(games), 1)
            self.assertEqual(games[0].prefix, prefix)
            self.assertEqual(games[0].launcher, exe)
            self.assertTrue(any("Shortcut prefix:" in m for m in messages))

    def test_backup_and_runtime_trees_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name in ("dot-steam.bak.123", "SteamLinuxRuntime_sniper"):
                directory = root / name
                directory.mkdir()
                (directory / "Battle.net.exe").touch()
            self.assertEqual(list(scan([root], metadata_only=True)), [])
            self.assertEqual(len(list(scan([root / "dot-steam.bak.123"], metadata_only=True))), 1)

    def test_agent_database_without_config_install_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            steam = root / "client"
            (steam / "config").mkdir(parents=True)
            (steam / "config/config.vdf").write_text("")
            (steam / "userdata/123/config").mkdir(parents=True)
            (steam / "userdata/0/config").mkdir(parents=True)
            prefix = root / "prefix/pfx"
            launcher = prefix / "drive_c/custom/Battle.net.exe"
            launcher.parent.mkdir(parents=True)
            launcher.touch()
            external = root / "External Games/Example"
            external.mkdir(parents=True)
            (prefix / "dosdevices").mkdir()
            (prefix / "dosdevices/d:").symlink_to(root / "External Games")
            database = prefix / "drive_c/metadata/product.db"
            database.parent.mkdir()
            database.write_bytes(
                product("example", "D:\\Example")
                + product("agent", "C:\\custom")
                + product("removed", "D:\\Missing")
            )
            messages = []
            found, games = discover([root], report=messages.append)
            self.assertEqual(found, [steam])
            self.assertEqual([g.product for g in games], ["example"])
            self.assertTrue(any("Skipping removed" in m for m in messages))
            self.assertTrue(any("Found 1 installed" in m for m in messages))

    def test_product_database_invalid_or_uninstalled(self):
        self.assertEqual(installations(product("example", "C:\\Game", installed=0)), [])
        with self.assertRaises(ValueError):
            installations(b"\x0a\xff")

    def test_metadata_scan_prunes_game_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".build.info").touch()
            (root / "Data").mkdir()
            (root / "Data/Battle.net.exe").touch()
            (root / "product.db").touch()
            self.assertEqual(list(scan([root], metadata_only=True)), [root / "product.db"])

    def test_custom_install_and_idempotence(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "custom client"
            prefix = base / "custom prefix/pfx"
            tool = base / "custom tool"

            def write(path, data=""):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)

            write(
                steam / "config/loginusers.vdf",
                '"users" { "76561197960265851" { "MostRecent" "1" } }',
            )
            (steam / "userdata/123/config").mkdir(parents=True)
            other = steam / "userdata/456/config/shortcuts.vdf"
            other.parent.mkdir(parents=True)
            other.write_bytes(encode([(0, b"shortcuts", [])]))
            write(prefix / "drive_c/Elsewhere/Battle.net.exe")
            write(
                prefix / "drive_c/Games/Example/.build.info",
                "Active!DEC:1|Product!STRING:0\n1|example\n",
            )
            write(
                prefix / "drive_c/users/user/Battle.net.config",
                json.dumps({"Games": {"EX": {"InstallPath": "C:\\Games\\Example"}}}),
            )
            write(prefix / "drive_c/windows/system32/cmd.exe")
            write(
                steam / "config/config.vdf",
                STEAM_CONFIG.format(mapping='"0" { "name" "proton_9" "config" "" "priority" "75" }'),
            )
            found, games = discover([base])
            self.assertEqual(found, [steam])
            self.assertEqual(len(games), 1)
            path = steam / "userdata/123/config/shortcuts.vdf"
            link(found, games, dry_run=True)
            self.assertFalse(path.exists())
            link(found, games)
            self.assertFalse((steam / "userdata/0/config/shortcuts.vdf").exists())
            original = path.read_bytes()
            other_linked = other.read_bytes()
            self.assertEqual(len(shortcut_entries(decode(other_linked))), 1)
            link(found, games)
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(other.read_bytes(), other_linked)
            self.assertEqual(encode(decode(original)), original)

            (shortcut,) = shortcut_entries(decode(original))
            values = fields(shortcut[2])
            self.assertEqual(values["exe"], f'"{prefix}/drive_c/windows/system32/cmd.exe"')
            self.assertEqual(
                values["launchoptions"],
                f'STEAM_COMPAT_DATA_PATH="{prefix.parent}" %command% '
                "/c C:\\bnet-launch-EX.bat",
            )
            script = (prefix / "drive_c/bnet-launch-EX.bat").read_bytes()
            self.assertIn(b'.\\Battle.net.exe --exec="launch EX" battlenet://EX', script)
            self.assertEqual(values["startdir"], f'"{prefix}/drive_c/Elsewhere/"')
            self.assertIn(b"\r\n", script)
            # No Proton is saved: Steam runs the link with its default (Proton Stable).
            mapping = textvdf.path(
                textvdf.loads((steam / "config/config.vdf").read_text()),
                "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping",
            )
            self.assertEqual([k for k, _ in mapping], ["0"])
            self.assertFalse((steam / "config/config.vdf.bak").exists())
            # wow-forever-deck's shortcut fields, in its order, with an empty ShortcutPath.
            self.assertEqual(
                [k for _, k, _ in shortcut[2]],
                [b"appid", b"AppName", b"Exe", b"StartDir", b"icon", b"ShortcutPath",
                 b"LaunchOptions", b"IsHidden", b"AllowDesktopConfig", b"AllowOverlay",
                 b"OpenVR", b"Devkit", b"DevkitGameID", b"DevkitOverrideAppID",
                 b"LastPlayTime", b"FlatpakAppID", b"tags"],
            )
            self.assertEqual(values["shortcutpath"], "")

    def test_names_come_from_install_and_flavor_folders(self):
        def names(records, flavors=()):
            with tempfile.TemporaryDirectory() as tmp:
                prefix = Path(tmp).resolve()
                for _, folder in records:
                    (prefix / "drive_c" / folder).mkdir(parents=True, exist_ok=True)
                for folder, flavor, product_id in flavors:
                    path = prefix / "drive_c" / folder / flavor
                    path.mkdir(parents=True)
                    if product_id:
                        (path / ".flavor.info").write_text(
                            f"Product Flavor!STRING:0\n{product_id}\n"
                        )
                database = prefix / "drive_c/product.db"
                database.write_bytes(
                    b"".join(product(uid, f"C:\\{folder}") for uid, folder in records)
                )
                games = installed_games(prefix, prefix / "launcher.exe", [database], lambda _: None)
                return {g.product: g.name for g in games}

        wow = "World of Warcraft"
        # Only WoW Forever installed: its single flavor folder names it.
        self.assertEqual(
            names([("wowf", wow)], [(wow, "_forever_", None)]),
            {"wowf": "World of Warcraft Forever"},
        )
        # Several versions in one folder, matched through .flavor.info.
        self.assertEqual(
            names(
                [("wow", wow), ("wow_classic_era", wow), ("wowf", wow), ("wow_ptr", wow),
                 ("fenris", "Diablo IV")],
                [(wow, "_retail_", "wow"), (wow, "_classic_era_", "wow_classic_era"),
                 (wow, "_forever_", "wowf"), (wow, "_ptr_", "wow_ptr")],
            ),
            {
                "wow": "World of Warcraft Retail",
                "wow_classic_era": "World of Warcraft Classic Era",
                "wowf": "World of Warcraft Forever",
                "wow_ptr": "World of Warcraft PTR",
                "fenris": "Diablo IV",
            },
        )
        # No flavor information: the product code tells look-alikes apart.
        self.assertEqual(
            names([("one", "Game"), ("two", "Game")]),
            {"one": "Game (one)", "two": "Game (two)"},
        )

    def test_old_shortcut_is_updated_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "steam"
            config = steam / "userdata/123/config"
            config.mkdir(parents=True)
            prefix = base / "compatdata/2147483650/pfx"
            (prefix / "drive_c/windows/system32").mkdir(parents=True)
            (prefix / "drive_c/windows/system32/cmd.exe").touch()
            (steam / "config").mkdir()
            (steam / "config/config.vdf").write_text(
                STEAM_CONFIG.format(
                    mapping='"2147483650" { "name" "proton_experimental" "config" "" "priority" "250" }'
                    '"0" { "name" "proton_9" "config" "" "priority" "75" }'
                )
            )
            marker = f"bnet-deck-link:{prefix}:wowf"
            entry = [
                (2, b"appid", struct.pack("<I", 2147483651)),
                (1, b"AppName", b"World of Warcraft (wowf)"),
                (1, b"Exe", b'"/usr/bin/python3"'),
                (1, b"LaunchOptions", b"runner.py ..."),
                (1, b"ShortcutPath", marker.encode()),
            ]
            path = config / "shortcuts.vdf"
            path.write_bytes(encode([(0, b"shortcuts", [(0, b"0", entry)])]))
            launcher = prefix / "drive_c/Program Files (x86)/Battle.net/Battle.net.exe"
            game = Game(prefix, launcher, "wowf", "World of Warcraft", "wowf")
            self.assertEqual([p.action for p in link([steam], [game])], ["Update"])
            (shortcut,) = shortcut_entries(decode(path.read_bytes()))
            values = fields(shortcut[2])
            self.assertEqual(values["appname"], "World of Warcraft")
            self.assertEqual(values["appid"], 2147483651)
            self.assertTrue(values["exe"].endswith('system32/cmd.exe"'))
            script = (prefix / "drive_c/bnet-launch-wowf.bat").read_text()
            self.assertIn('.\\Battle.net.exe --exec="launch WoWF"', script)
            self.assertIn('start "" /min cmd /c C:\\bnet-wowf-delay.bat', script)
            delayed = (prefix / "drive_c/bnet-wowf-delay.bat").read_text()
            self.assertIn('.\\Battle.net.exe --exec="launch WoWF"', delayed)
            self.assertEqual(values["startdir"], f'"{launcher.parent}/"')
            # The old marker is cleared; the shortcut is still recognised as ours.
            self.assertEqual(values["shortcutpath"], "")
            config_vdf = steam / "config/config.vdf"

            def saved():
                mapping = textvdf.path(
                    textvdf.loads(config_vdf.read_text()),
                    "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping",
                )
                return {k: dict(v)["name"] for k, v in mapping}

            # Nothing saved for the link: Steam's default applies.
            self.assertNotIn("2147483651", saved())
            (plan,) = link([steam], [game])
            self.assertEqual((plan.action, plan.proton), ("Unchanged", ""))

            # --proton saves a version, like wow-forever-deck's option.
            (plan,) = link([steam], [game], proton="proton_63")
            self.assertEqual((plan.action, plan.proton), ("Update", "proton_63"))
            self.assertEqual(saved()["2147483651"], "proton_63")
            # A version chosen on purpose stays on later runs.
            (plan,) = link([steam], [game])
            self.assertEqual((plan.action, plan.proton), ("Unchanged", "proton_63"))

            # The proton_experimental earlier versions saved is removed again.
            config_vdf.write_text(config_vdf.read_text().replace("proton_63", "proton_experimental"))
            (plan,) = link([steam], [game])
            self.assertEqual((plan.action, plan.proton), ("Update", ""))
            self.assertNotIn("2147483651", saved())
            # Other shortcuts' settings are untouched.
            self.assertEqual(saved()["2147483650"], "proton_experimental")

            # Scripts from the old C:\\bnet-deck-link\\ folder are cleaned up.
            legacy = prefix / "drive_c/bnet-deck-link"
            legacy.mkdir()
            (legacy / "launch-wowf.bat").write_text("old")
            (plan,) = link([steam], [game])
            self.assertEqual(plan.action, "Update")
            self.assertFalse(legacy.exists())

    def test_battle_net_outside_prefix_starts_in_its_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / ".local/share/Steam"
            (steam / "userdata/123/config").mkdir(parents=True)
            prefix = steam / "steamapps/compatdata/2147483650/pfx"
            (prefix / "drive_c/windows/system32").mkdir(parents=True)
            (prefix / "drive_c/windows/system32/cmd.exe").touch()
            folder = base / "Battle.net"
            folder.mkdir()
            (folder / "Battle.net Launcher.exe").touch()
            (folder / "Battle.net.exe").touch()
            game = Game(prefix, folder / "Battle.net Launcher.exe", "wowf", "World of Warcraft", "wowf")
            link([steam], [game])
            path = steam / "userdata/123/config/shortcuts.vdf"
            (shortcut,) = shortcut_entries(decode(path.read_bytes()))
            values = fields(shortcut[2])
            self.assertEqual(values["startdir"], f'"{folder}/"')
            self.assertEqual(
                values["launchoptions"],
                f'STEAM_COMPAT_DATA_PATH="{prefix.parent}" %command% '
                "/c C:\\bnet-launch-wowf.bat",
            )
            # wow-forever-deck's scripts, exactly.
            self.assertEqual(
                (prefix / "drive_c/bnet-launch-wowf.bat").read_bytes(),
                b"@echo off\r\n"
                b'start "" /min cmd /c C:\\bnet-wowf-delay.bat\r\n'
                b'.\\Battle.net.exe --exec="launch WoWF" battlenet://WoWF\r\n',
            )
            self.assertEqual(
                (prefix / "drive_c/bnet-wowf-delay.bat").read_bytes(),
                b"@echo off\r\nping -n 16 127.0.0.1 >nul\r\n"
                b'.\\Battle.net.exe --exec="launch WoWF"\r\n',
            )

    def test_hidden_console_experiment_is_switched_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "steam"
            config = steam / "userdata/123/config"
            config.mkdir(parents=True)
            compat = base / "compatdata/2147483650"
            system32 = compat / "pfx/drive_c/windows/system32"
            system32.mkdir(parents=True)
            (system32 / "cmd.exe").touch()
            folder = base / "Battle.net"
            folder.mkdir()
            (folder / "Battle.net.exe").touch()
            drive_c = compat / "pfx/drive_c"
            (drive_c / "bnet-launch-wowf.vbs").write_text("hidden launcher")
            entry = [
                (2, b"appid", struct.pack("<I", 2147483651)),
                (1, b"AppName", b"World of Warcraft"),
                (1, b"Exe", f'"{system32}/wscript.exe"'.encode()),
                (
                    1,
                    b"LaunchOptions",
                    f'STEAM_COMPAT_DATA_PATH="{compat}" %command% C:\\bnet-launch-wowf.vbs'.encode(),
                ),
            ]
            path = config / "shortcuts.vdf"
            path.write_bytes(encode([(0, b"shortcuts", [(0, b"0", entry)])]))
            game = Game(compat / "pfx", folder / "Battle.net.exe", "wowf", "World of Warcraft", "wowf")
            self.assertEqual([p.action for p in link([steam], [game])], ["Update"])
            (shortcut,) = shortcut_entries(decode(path.read_bytes()))
            values = fields(shortcut[2])
            self.assertEqual(values["appid"], 2147483651)
            self.assertEqual(values["exe"], f'"{system32}/cmd.exe"')
            self.assertTrue(values["launchoptions"].endswith("/c C:\\bnet-launch-wowf.bat"))
            self.assertFalse((drive_c / "bnet-launch-wowf.vbs").exists())
            self.assertTrue((drive_c / "bnet-wowf-delay.bat").exists())

    def test_remove_undoes_link_and_keeps_everything_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "steam"
            config = steam / "userdata/123/config"
            config.mkdir(parents=True)
            prefix = base / "compatdata/2147483650/pfx"
            (prefix / "drive_c/windows/system32").mkdir(parents=True)
            (prefix / "drive_c/windows/system32/cmd.exe").touch()
            (prefix / "drive_c/Battle.net.exe").touch()
            (steam / "config").mkdir()
            config_vdf = steam / "config/config.vdf"
            config_vdf.write_text(
                STEAM_CONFIG.format(mapping='"0" { "name" "proton_9" "config" "" "priority" "75" }')
            )
            own = [(1, b"AppName", b"Battle.net"), (2, b"appid", struct.pack("<I", 2147483650))]
            path = config / "shortcuts.vdf"
            path.write_bytes(encode([(0, b"shortcuts", [(0, b"0", own)])]))
            games = [
                Game(prefix, prefix / "drive_c/Battle.net.exe", p, p.upper(), p)
                for p in ("wow", "fen")
            ]
            link([steam], games)
            self.assertEqual(len(shortcut_entries(decode(path.read_bytes()))), 3)

            (prefix / "drive_c/bnet-deck-link").mkdir()
            (prefix / "drive_c/bnet-deck-link/launch-wow.log").write_text("launched")
            # 2 shortcuts, 4 scripts, 1 leftover from the old folder.
            self.assertEqual(len(unlink([steam], dry_run=True)), 2 + 4 + 1)
            self.assertEqual(len(shortcut_entries(decode(path.read_bytes()))), 3)
            unlink([steam])

            (shortcut,) = shortcut_entries(decode(path.read_bytes()))
            self.assertEqual(shortcut, (0, b"0", own))
            mapping = textvdf.path(
                textvdf.loads(config_vdf.read_text()),
                "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping",
            )
            self.assertEqual([k for k, _ in mapping], ["0"])
            self.assertFalse((prefix / "drive_c/bnet-deck-link").exists())
            self.assertEqual(sorted(p.name for p in (prefix / "drive_c").glob("*.bat")), [])
            self.assertTrue((config / "shortcuts.vdf.bak").exists())
            self.assertEqual(unlink([steam]), [])

    def test_status_reports_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "steam"
            (steam / "userdata/123/config").mkdir(parents=True)
            (steam / "config").mkdir()
            (steam / "config/config.vdf").write_text(
                STEAM_CONFIG.format(mapping='"0" { "name" "proton_9" "config" "" "priority" "75" }')
            )
            prefix = base / "compatdata/2147483650/pfx"
            (prefix / "drive_c/windows/system32").mkdir(parents=True)
            (prefix / "drive_c/windows/system32/cmd.exe").touch()
            folder = base / "Battle.net"
            folder.mkdir()
            (folder / "Battle.net.exe").touch()
            game = Game(prefix, folder / "Battle.net.exe", "wowf", "World of Warcraft", "wowf")
            link([steam], [game])
            report = status([steam])
            self.assertIn(f"Steam: {steam}", report)
            self.assertIn(f'  Start in:       "{folder}/"', report)
            self.assertIn("  Proton:         Steam default", report)
            self.assertIn("  Scripts found:  True / True", report)
            self.assertIn("  Battle.net.exe in Start in: True", report)
            self.assertIn("  Separate prefix for this app ID: none", report)
            stored, computed = report[-2].split(": ")[1].split(" / ")
            self.assertEqual(stored, computed)

    def test_status_shows_hand_made_cmd_launcher_and_its_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            steam = base / "steam"
            config = steam / "userdata/123/config"
            config.mkdir(parents=True)
            (steam / "config").mkdir()
            (steam / "config/config.vdf").write_text(
                STEAM_CONFIG.format(
                    mapping='"2147483700" { "name" "proton_10" "config" "" "priority" "250" }'
                )
            )
            compat = base / "compatdata/3387370069"
            drive_c = compat / "pfx/drive_c"
            drive_c.mkdir(parents=True)
            (drive_c / "launch-wowf.bat").write_text(
                '@echo off\r\nstart "" /min cmd /c C:\\wowf-delay.bat\r\n'
            )
            (drive_c / "wowf-delay.bat").write_text("@echo off\r\nping -n 16 127.0.0.1 >nul\r\n")
            entry = [
                (2, b"appid", struct.pack("<I", 2147483700)),
                (1, b"AppName", b"World of Warcraft Forever"),
                (1, b"Exe", f'"{drive_c}/windows/system32/cmd.exe"'.encode()),
                (1, b"StartDir", b"/home/deck/Battle.net/"),
                (
                    1,
                    b"LaunchOptions",
                    f'STEAM_COMPAT_DATA_PATH="{compat}" %command% /c C:\\launch-wowf.bat'.encode(),
                ),
            ]
            (config / "shortcuts.vdf").write_bytes(encode([(0, b"shortcuts", [(0, b"0", entry)])]))
            report = status([steam])
            self.assertIn(
                "Other launcher: World of Warcraft Forever (Steam profile 123, app ID 2147483700)",
                report,
            )
            self.assertIn("  Proton:         proton_10", report)
            self.assertIn("  C:\\launch-wowf.bat:", report)
            self.assertIn('    start "" /min cmd /c C:\\wowf-delay.bat', report)
            self.assertIn("  C:\\wowf-delay.bat:", report)
            self.assertIn("    ping -n 16 127.0.0.1 >nul", report)

    def test_text_vdf_round_trip_keeps_unrelated_entries(self):
        text = '"Root"\n{\n\t"Key"\t\t"a \\"quoted\\" C:\\\\path"\n\t"Child"\n\t{\n\t}\n}\n'
        self.assertEqual(textvdf.dumps(textvdf.loads(text)), text)
        for broken in ('"a" {', '"a" "b" }', '"a" { "b" [$WIN32] }'):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                textvdf.loads(broken)

    def test_symlink_cycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "loop").symlink_to(root)
            (root / "file").touch()
            self.assertEqual(list(scan([root])), [root.absolute() / "file"])

    def test_malformed_vdf(self):
        with self.assertRaises(ValueError):
            decode(b"\x00broken")

    def test_wine_drive_links_not_scanned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "dosdevices").mkdir()
            (root / "dosdevices/z:").symlink_to("/")
            self.assertEqual(list(scan([root])), [])

    def test_unknown_fields_survive(self):
        items = [
            (0, b"shortcuts", [(0, b"9", [(1, b"custom", b"value"), (7, b"id", b"12345678")])])
        ]
        self.assertEqual(decode(encode(items)), items)

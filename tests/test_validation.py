"""Regression coverage for invalid metadata and writes that must not happen."""

import tempfile
import unittest
from pathlib import Path

from bnet_deck_link.discovery import Game, windows_path
from bnet_deck_link.shortcuts import link
from bnet_deck_link.products import installations
from bnet_deck_link.vdf import encode, shortcut_entries


class Validation(unittest.TestCase):
    def test_wrong_product_wire_type_is_a_value_error(self):
        for data in (b"\x08\x01", b"\x0a\x02\x08\x01"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                installations(data)

    def test_invalid_shortcut_root_is_rejected(self):
        with self.assertRaises(ValueError):
            shortcut_entries([(0, b"wrong", [])])

    def test_invalid_binary_scalar_is_rejected(self):
        with self.assertRaises(ValueError):
            encode([(2, b"appid", b"\x01")])

    def test_relative_installation_path_is_rejected(self):
        with self.assertRaises(ValueError):
            windows_path(Path("/prefix"), "relative/game")

    def test_invalid_later_game_writes_nothing(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            steam = base / "steam"
            (steam / "userdata/123/config").mkdir(parents=True)
            good = base / "good/pfx"
            (good / "drive_c/windows/system32").mkdir(parents=True)
            (good / "drive_c/windows/system32/cmd.exe").touch()
            games = [
                Game(good, good / "drive_c/Battle.net.exe", "example", "Example"),
                Game(base / "bad/pfx", base / "bad/Battle.net.exe", "other", "Other"),
            ]
            with self.assertRaisesRegex(ValueError, "cmd.exe"):
                link([steam], games)
            self.assertFalse((steam / "userdata/123/config/shortcuts.vdf").exists())
            self.assertEqual(list((good / "drive_c").glob("*.bat")), [])

import subprocess
import unittest
from unittest.mock import patch

from bnet_deck_link.steam import paused, reopen


class Restart(unittest.TestCase):
    @patch("bnet_deck_link.steam.subprocess.Popen")
    @patch("bnet_deck_link.steam.running", return_value=False)
    def test_closed_steam_stays_closed(self, running, popen):
        with paused([]):
            pass
        popen.assert_not_called()

    @patch("bnet_deck_link.steam.shutil.which", return_value=None)
    @patch("bnet_deck_link.steam.subprocess.Popen")
    @patch("bnet_deck_link.steam.command", return_value=["steam"])
    @patch("bnet_deck_link.steam.busy", return_value=False)
    @patch("bnet_deck_link.steam.running", side_effect=[True, False, False])
    def test_restart_even_after_write_error(self, running, busy, command, popen, which):
        with self.assertRaises(OSError):
            with paused([]):
                raise OSError("write failed")
        self.assertEqual(
            [c.args[0] for c in popen.call_args_list], [["steam", "-shutdown"], ["steam"]]
        )

    @patch("bnet_deck_link.steam.subprocess.Popen")
    @patch("bnet_deck_link.steam.busy", return_value=True)
    @patch("bnet_deck_link.steam.running", return_value=True)
    def test_busy_prevents_shutdown(self, running, busy, popen):
        with self.assertRaisesRegex(ValueError, "running"):
            with paused([]):
                self.fail("Must not write")
        popen.assert_not_called()

    @patch("bnet_deck_link.steam.time.monotonic", side_effect=[0, 61])
    @patch("bnet_deck_link.steam.subprocess.Popen")
    @patch("bnet_deck_link.steam.command", return_value=["steam"])
    @patch("bnet_deck_link.steam.busy", return_value=False)
    @patch("bnet_deck_link.steam.running", return_value=True)
    def test_timeout_prevents_write(self, running, busy, command, popen, monotonic):
        with self.assertRaisesRegex(ValueError, "60 seconds"):
            with paused([]):
                self.fail("Must not write")
        self.assertEqual(popen.call_count, 1)


class Reopen(unittest.TestCase):
    @patch.dict("os.environ", {"XDG_RUNTIME_DIR": "/run/user/1000"})
    @patch("bnet_deck_link.steam.shutil.which", return_value="/usr/bin/systemd-run")
    @patch("bnet_deck_link.steam.subprocess.Popen")
    def test_steam_gets_its_own_app_scope(self, popen, which):
        # systemd-run keeps running as Steam: no fallback start.
        popen.return_value.wait.side_effect = subprocess.TimeoutExpired("systemd-run", 3)
        reopen(["/usr/bin/steam"])
        (call,) = popen.call_args_list
        command = call.args[0]
        self.assertEqual(command[:4], ["systemd-run", "--user", "--scope", "--quiet"])
        self.assertRegex(command[4], r"^--unit=app-steam-[0-9a-f]{8}\.scope$")
        self.assertEqual(command[-2:], ["--", "/usr/bin/steam"])

    @patch.dict("os.environ", {"XDG_RUNTIME_DIR": "/run/user/1000"})
    @patch("bnet_deck_link.steam.shutil.which", return_value="/usr/bin/systemd-run")
    @patch("bnet_deck_link.steam.subprocess.Popen")
    def test_falls_back_when_scope_fails(self, popen, which):
        popen.return_value.wait.return_value = 1
        reopen(["/usr/bin/steam"])
        self.assertEqual(popen.call_count, 2)
        self.assertEqual(popen.call_args_list[-1].args[0], ["/usr/bin/steam"])

    @patch("bnet_deck_link.steam.shutil.which", return_value=None)
    @patch("bnet_deck_link.steam.subprocess.Popen")
    def test_plain_start_without_systemd(self, popen, which):
        reopen(["/usr/bin/steam"])
        (call,) = popen.call_args_list
        self.assertEqual(call.args[0], ["/usr/bin/steam"])

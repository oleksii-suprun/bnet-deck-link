import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bnet_deck_link.__main__ import main
from bnet_deck_link.discovery import Game
from bnet_deck_link.shortcuts import LinkResult


class Output(unittest.TestCase):
    def run_cli(self, verbose=False, found=True, actions=("Add",), proton=""):
        game = Game(Path("/prefix"), Path("/launcher"), "example", "Example")

        def discover(roots, report):
            report("Scan root: /private/path")
            report("Ignoring non-Linux Steam library path: S:\\")
            return ([Path("/steam")], [game] if found else [])

        stdout, stderr = StringIO(), StringIO()
        args = ["bnet-deck-link", "--dry-run"] + (["-v"] if verbose else [])
        with (
            patch("sys.argv", args),
            patch("bnet_deck_link.__main__.roots", return_value=[]),
            patch("bnet_deck_link.__main__.discover", side_effect=discover),
            patch(
                "bnet_deck_link.__main__.link",
                return_value=[
                    LinkResult(game, Path("/steam/userdata") / str(123 + i), action, proton=proton)
                    for i, action in enumerate(actions)
                ],
            ) as link,
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            result = main()
            if found:
                self.assertTrue(link.call_args.kwargs["dry_run"])
        return result, stdout.getvalue(), stderr.getvalue()

    def test_default_output_is_concise(self):
        result, out, err = self.run_cli()
        self.assertEqual(result, 0)
        self.assertIn("Scanning for Steam", err)
        self.assertIn("Found 1 Steam installation", out)
        self.assertIn("Add: Example", out)
        self.assertIn("no changes made", out)
        self.assertNotIn("/private/path", err)
        self.assertNotIn("Ignoring non-Linux", err)

    def test_verbose_preserves_diagnostics(self):
        result, out, err = self.run_cli(verbose=True)
        self.assertEqual(result, 0)
        self.assertIn("Scan root: /private/path", err)
        self.assertIn("Ignoring non-Linux", err)

    def test_failure_suggests_verbose(self):
        result, out, err = self.run_cli(found=False)
        self.assertEqual(result, 1)
        self.assertIn("no installed Battle.net games", err)
        self.assertIn("--dry-run --verbose", err)

    def test_multiple_profiles_show_game_once(self):
        _, out, _ = self.run_cli(actions=("Unchanged", "Add", "Add"))
        self.assertEqual(out.count("Example"), 1)
        self.assertIn("Add: Example", out)
        self.assertNotIn("Steam profile", out)

    def test_verbose_lists_profile_results(self):
        _, out, _ = self.run_cli(verbose=True, actions=("Unchanged", "Add"))
        self.assertEqual(out.count("Example"), 1)
        self.assertIn("Steam profile 123: Unchanged", out)
        self.assertIn("Steam profile 124: Add", out)

    def test_shows_proton_version(self):
        _, out, _ = self.run_cli(proton="proton_9")
        self.assertIn("Add: Example (Proton: proton_9)", out)

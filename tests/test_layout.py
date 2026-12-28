import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from krapollibot import handlers, storage

ROOT = Path(__file__).resolve().parents[1]


class LayoutTests(unittest.TestCase):
    def test_assets_and_database_paths(self):
        for name in ("ilmeeni.jpg", "goofy-ahh-sounds.mp3"):
            self.assertTrue((handlers.MEDIA_DIR / name).is_file())
        expected = Path(os.environ.get("KRAPOLLI_DATA_DIR") or ROOT)
        self.assertEqual(storage.DB_PATH, expected / "krapolli.sqlite3")

    def test_offline_launchers_from_another_directory(self):
        with tempfile.TemporaryDirectory() as work:
            env = dict(os.environ, KRAPOLLI_DATA_DIR=work)
            for args in (
                ("migrate.py", "--empty", "--output", str(Path(work) / "krapolli.sqlite3")),
                ("recovery.py", "check"),
            ):
                subprocess.run([sys.executable, "-B", ROOT / args[0], *args[1:]],
                               cwd=work, env=env, check=True, capture_output=True)

    def test_bot_entrypoints_share_main(self):
        import runpy
        with patch("krapollibot.app.main") as main:
            runpy.run_path(str(ROOT / "Sanuli_bot.py"), run_name="__main__")
            runpy.run_module("krapollibot", run_name="__main__")
            self.assertEqual(main.call_count, 2)

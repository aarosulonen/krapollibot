import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from krapollibot.credentials import load_token


class CredentialsTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.directory / "bot_token"
        self.token = "42:" + "a" * 35
        self.path.write_text(self.token + "\n")
        self.path.chmod(0o600)
        self.enterContext(patch.dict(os.environ, {"KRAPOLLI_TOKEN_FILE": str(self.path)}, clear=True))

    def test_file_and_systemd(self):
        self.assertEqual(load_token(), self.token)
        os.environ["CREDENTIALS_DIRECTORY"] = str(self.directory)
        os.environ["KRAPOLLI_TOKEN_FILE"] = "/missing"
        self.assertEqual(load_token(), self.token)

    def test_no_fallback_or_relative_paths(self):
        for path in ("", "bot_token", str(self.directory / "missing")):
            os.environ["KRAPOLLI_TOKEN_FILE"] = path
            with self.assertRaises(RuntimeError):
                load_token()

    def test_reject_insecure_files(self):
        self.path.chmod(0o644)
        with self.assertRaises(RuntimeError):
            load_token()
        self.path.chmod(0o600)
        link = self.directory / "link"
        link.symlink_to(self.path)
        os.environ["KRAPOLLI_TOKEN_FILE"] = str(link)
        with self.assertRaises(RuntimeError):
            load_token()

    def test_malformed_secret_not_disclosed(self):
        for value in (self.token + "\nextra", "42:" + "b" * 512, "BOT_TOKEN = 'dummy'"):
            self.path.write_text(value)
            with self.assertRaisesRegex(RuntimeError, "^Invalid credential format$"):
                load_token()

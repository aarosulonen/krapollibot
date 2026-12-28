import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from krapollibot import storage


class DatabasePermissionsTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "test.sqlite3"
        self.enterContext(patch.object(storage, "DB_PATH", self.path))

    def test_explicit_creation_is_private_and_runtime_can_reopen(self):
        with closing(storage.connect(self.path)) as conn, conn:
            storage.initialize(conn)
            conn.execute("INSERT INTO import_gate VALUES (1, 1)")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        storage.require_database()

    def test_runtime_refuses_exposed_database_before_sqlite_opens_it(self):
        self.path.touch()
        for mode in (0o640, 0o604, 0o620, 0o666):
            with self.subTest(mode=mode), patch.object(storage.sqlite3, "connect") as connect:
                self.path.chmod(mode)
                with self.assertRaisesRegex(RuntimeError, "chmod 600"):
                    storage.require_database()
                connect.assert_not_called()
                self.assertEqual(self.path.stat().st_mode & 0o777, mode)

    def test_runtime_refuses_symlink(self):
        target = self.path.with_suffix(".other")
        target.touch(mode=0o600)
        self.path.symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "regular"):
            storage.connect()

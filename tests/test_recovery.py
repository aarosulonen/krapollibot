from contextlib import closing, redirect_stderr, redirect_stdout
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from krapollibot.tools import migrate
from krapollibot.tools import recovery
from krapollibot import storage as db


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.enterContext(patch.object(db, "DB_PATH", self.root / "test.sqlite3"))
        migrate.migrate(None, db.DB_PATH)

    def cli(self, *args):
        with patch("sys.argv", ["recovery.py", *args]), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            recovery.main()

    def queue(self):
        for uid, option in [(5, 1), (6, 2), (5, 4), (6, None), (7, 0)]:
            db.queue_vote("p", uid, option, "same", "2026-01-01 09:00:00")

    def test_attach_replays_edits_retractions_and_zero_once(self):
        self.queue()
        db.begin_publication(-1, "2026-01-01")
        with self.assertRaises(SystemExit):
            self.cli("check")
        args = ("attach", "--chat", "-1", "--message", "14", "--poll", "p")
        with self.assertRaises(SystemExit):
            self.cli(*args)
        self.assertIn(-1, db.pending_publications())
        self.cli(*args, "--confirmed")
        self.cli("check")
        self.assertEqual(db.active_polls(), {-1: (14, "2026-01-01")})
        self.assertEqual([(r[5], r[2]) for r in db.read_poll_answers(-1)], [("5","4"),("7","0")])
        with self.assertRaises(SystemExit):
            self.cli(*args, "--confirmed")

    def test_replay_failure_rolls_back_everything(self):
        self.queue()
        db.begin_publication(-1, "2026-01-01")
        replay = db._replay
        def fail(*args):
            replay(*args)
            raise sqlite3.OperationalError("simulated failure")
        with patch.object(db, "_replay", fail), self.assertRaises(sqlite3.OperationalError):
            db.record_poll(-1, 3, "p", "2026-01-01")
        self.assertEqual(db.active_polls(), {})
        self.assertEqual(db.pending_publications(), {-1: "2026-01-01"})
        with closing(db.connect()) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM unrouted_votes").fetchone()[0], 5)
        self.cli("not-sent", "--chat", "-1", "--confirmed")
        self.cli("closed", "--chat", "-2", "--poll", "p", "--confirmed")
        self.assertEqual(len(db.read_poll_answers(-2)), 2)
        self.assertEqual(db.active_polls(), {})
        self.cli("check")

    def test_restore_snapshot_after_post_start_changes(self):
        db.record_poll(-1, 3, "p", "2026-01-01")
        db.store_poll_answer("p", -1, 4, "2026-01-01 09:00:00", "name", 8)
        out = self.root / "restored.sqlite3"
        self.cli("backup", "--output", str(out))
        db.delete_poll_answer("p", -1, 8)
        with self.assertRaises(SystemExit):
            self.cli("backup", "--output", str(out))
        with patch.object(db, "DB_PATH", out):
            self.cli("check")
            self.assertEqual(db.get_chat_id_from_poll_id("p"), -1)
            self.assertEqual(db.read_poll_answers(-1)[0][2], "4")
        self.assertEqual(db.read_poll_answers(-1), [])

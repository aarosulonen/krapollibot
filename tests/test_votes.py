import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from krapollibot import analysis
from krapollibot import storage as db


class VoteTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        self.enterContext(patch.object(db, "DB_PATH", self.path))
        with closing(db.connect(self.path)) as conn, conn:
            db.initialize(conn)
        db.record_poll(-1, 3, "a", "2026-01-01")
        db.record_poll(-2, 3, "b", "2026-01-01")

    def test_vote_identity_and_retraction(self):
        for poll, chat, user, score in (("a", -1, 7, 1), ("b", -2, 7, 2),
                                        ("a", -1, 8, 3), ("a", -1, 7, 5)):
            db.store_poll_answer(poll, chat, score, "2026-01-01 09:00:00", "same", user)
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 7), (5, 1))
        db.delete_poll_answer("a", -1, 7)
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 7), (None, None))
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 8), (3, 1))
        self.assertEqual(analysis.calculate_average_option_for_user(-2, 7), (2, 1))

    def test_atomic_poll_conflict(self):
        with self.assertRaises((ValueError, sqlite3.IntegrityError)):
            db.record_poll(-3, 8, "a", "2026-01-02")
        self.assertNotIn(-3, db.active_polls())
        self.assertEqual(db.get_chat_id_from_poll_id("a"), -1)

    def test_no_implicit_database(self):
        with patch.object(db, "DB_PATH", self.path.with_name("missing.sqlite3")):
            with self.assertRaises(RuntimeError):
                db.require_database()
            self.assertFalse(db.DB_PATH.exists())

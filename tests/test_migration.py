import csv
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from krapollibot import analysis
from krapollibot.tools import migrate
from krapollibot import storage


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = self.root / "krapolli.sqlite3"
        self.enterContext(patch.object(storage, "DB_PATH", self.target))

    def write(self, name, rows):
        with (self.root / name).open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows(rows)

    def test_import_and_live_operations(self):
        stamp = "2026-03-04 09:00:00"
        rows = [
            ["-1", "a", "5", stamp, "one", "0"],
            ["-1", "a", "4", "", "two", "0"],
            ["-1", "a", "2", "", "one", "8"],
            ["-1", "b", "4", stamp, "other", "8"],
            ["-1", "b", "1", "null", "legacy"],
            ["-1", "b", "7", "", "raw,\nfield", "8", "extra"],
            ["", "b", "3", stamp, "no chat", "8"],
            ["-1", "a", "1", stamp, "duplicate", "8"],
        ]
        self.write(migrate.ANSWERS, rows)
        self.write(migrate.GROUPS, [["-1"], ["-3"]])
        self.write(migrate.ACTIVE, [["-1", "9"], ["-2", "7", "2026-03-04"]])
        self.write(migrate.MAPPING, [["a", "-1"], ["b", "-1"], ["c", "-2"]])
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        report = migrate.migrate(self.root, self.target)
        self.assertEqual(report, migrate.verify(self.target, self.root))
        self.assertEqual(report["issues"]["duplicate_vote"], 2)
        self.assertEqual(report["issues"]["invalid_vote"], 1)
        self.assertEqual(report["issues"]["missing_link"], 1)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o600)
        self.assertFalse(report["ready"])
        with self.assertRaises(RuntimeError):
            storage.require_database()
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute("SELECT chat_id FROM groups ORDER BY chat_id").fetchall(),
                             [(-3,), (-2,), (-1,)])
            self.assertEqual(report["source_rows"][migrate.GROUPS], 2)
        self.assertEqual(storage.active_polls(), {-1: (9, ""), -2: (7, "2026-03-04")})
        self.assertEqual(storage.get_chat_id_from_poll_id("c"), -2)
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 8), (4, 1))
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 0), (None, None))
        self.assertEqual(analysis.last_5_krapula(-1), (stamp, "one", None))
        storage.delete_poll_answer("a", -1, 0)
        storage.store_poll_answer("a", -1, 1, stamp, "changed", 8)
        storage.delete_poll_answer("b", -1, 8)
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 8), (1, 1))
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM votes WHERE user_id IS NULL").fetchone()[0], 3)
            archived = db.execute("SELECT raw_json FROM legacy_rows WHERE filename=? ORDER BY source_row",
                                  (migrate.ANSWERS,))
            self.assertEqual([json.loads(r) for r, in archived], rows)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        with self.assertRaises(ValueError):
            migrate.verify(self.target, self.root)

    def test_contradictory_chats_never_leak_votes(self):
        self.write(migrate.ANSWERS, [["-1", "p", "2", "", "x", "4"]])
        self.write(migrate.MAPPING, [["p", "-2"]])
        migrate.migrate(self.root, self.target)
        self.assertIsNone(storage.get_chat_id_from_poll_id("p"))
        for chat in (-1, -2):
            self.assertEqual(storage.read_poll_answers(chat), [])

    def test_no_overwrite_or_partial_publication(self):
        with self.assertRaises(FileNotFoundError):
            migrate.migrate(self.root, self.target)
        self.assertFalse(self.target.exists())
        with patch.object(migrate, "verify", side_effect=ValueError), self.assertRaises(ValueError):
            migrate.migrate(None, self.target)
        self.assertFalse(self.target.exists())
        migrate.migrate(None, self.target)
        with closing(storage.connect()) as db, db:
            db.execute("INSERT INTO groups(chat_id) VALUES(42)")
        with self.assertRaises(FileExistsError):
            migrate.migrate(None, self.target)
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute("SELECT chat_id FROM groups").fetchall(), [(42,)])

    def test_changed_source_is_detected(self):
        self.write(migrate.ANSWERS, [["-1", "x", "1", "", "", "7"]])
        migrate.migrate(self.root, self.target)
        self.write(migrate.ANSWERS, [["-1", "x", "2", "", "", "7"]])
        with self.assertRaises(ValueError):
            migrate.verify(self.target, self.root)

    def cli(self, *flags, code=2):
        result = subprocess.run(
            [sys.executable, Path(__file__).resolve().parents[1] / "migrate.py", "--source", self.root,
             "--output", self.target, *flags], capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stderr)
        return json.loads(result.stdout)

    def test_strict_ids_and_columns(self):
        for value in ("1_2", "+2", "02", " 2", "2 ", "٢", "0", "-0", "9" * 10000):
            self.assertIsNone(migrate.number(value))
        self.write(migrate.ANSWERS, [
            ["-1", "x", "1", "", "x", "1_2"],
            ["-1", "y", "2", "", "y", "12", "extra"],
            ["-1", "z", "3", "2024-1-2 2:03:04", "z", "13"],
        ])
        report = self.cli()
        for issue in ("invalid_user", "invalid_vote", "invalid_timestamp"):
            self.assertEqual(report["blockers"][issue], 1)
        self.assertEqual(report["legacy_rows"], 3)
        self.assertEqual(report["undated_votes"], 2)
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 12), (None, None))

    def test_active_blocks_even_with_acknowledgements(self):
        self.write(migrate.ANSWERS, [["-1", "p", "2", "", "legacy"]])
        self.write(migrate.ACTIVE, [["-1", "4"], ["-1", "5"], ["-2", "7"]])
        flags = ["--allow-missing", migrate.MAPPING]
        report = self.cli(*flags)
        self.assertEqual(report["blockers"], {"duplicate_active": 2, "unlinked_active": 1})
        self.assertEqual(storage.active_polls(), {-2: (7, "")})
        self.assertEqual(report, self.cli("--verify", *flags))
        with self.assertRaises(RuntimeError):
            storage.require_database()

    def test_missing_poll_retains_personal_history(self):
        self.write(migrate.ANSWERS, [
            ["-1", "", "1", "", "x", "7"],
            ["-1", "null", "3", "null", "x", "7"],
            ["-1", "p", "8", "", "y"],
            ["", "q", "4", "", "x", "7"],
            ["", "q", "5", "", "x", "7"],
        ])
        flags = [arg for name in migrate.OPTIONAL for arg in ("--allow-missing", name)]
        flags += ["--allow-archived", "invalid_score", "--allow-archived", "missing_link"]
        report = self.cli(*flags, code=0)
        self.assertEqual(report, self.cli("--verify", *flags, code=0))
        self.assertTrue(report["ready"])
        storage.require_database()
        self.assertEqual(analysis.calculate_average_option_for_user(-1, 7), (2, 2))
        with closing(storage.connect()) as db:
            self.assertEqual(db.execute("""SELECT poll_id,answered_at FROM polls
                JOIN votes ON polls.id=votes.poll_ref""").fetchall(), [(None, None)] * 2)

    def test_zero_usable_and_missing_files(self):
        self.write(migrate.ANSWERS, [["-1", "p", "9", "", "x"]])
        report = self.cli("--allow-archived", "invalid_score")
        self.assertEqual(set(report["missing_files"]), set(migrate.OPTIONAL))
        self.assertIn("no_usable_votes", report["blockers"])
        self.assertTrue(self.target.exists())
        self.assertEqual(report["legacy_rows"], 1)

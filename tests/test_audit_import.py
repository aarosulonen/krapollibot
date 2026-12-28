import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from krapollibot.tools import audit_import
from krapollibot.tools import migrate
from krapollibot import storage


class IndependentAuditTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)
        rows = {
            "registered_groups.csv": [[-4], [-4], ["invalid"]],
            "last_polls.csv": [[-1, 23, "2024-02-29"], [-3, 5], [-3, 6], ["bad"]],
            "poll_id_to_chat_id.csv": [["a", -1], ["b", -2], ["c", -1], ["bad"]],
            "answers_data.csv": [
                [-1, "a", 0, "2024-02-29 12:34:56", "ä,\nx", 7],
                [-2, "b", 5, "", "same", 7],
                [-2, "b", 2, "null", "same", 0],
                [-2, "c", 2, "", "conflict", 8],
                ["", "b", 3, "", "unknown chat", 9],
                [-1, "", 3, "", "legacy"],
                [-1, "null", 3, "", "legacy"],
                [-1, "d", 3, "", "duplicate", 7],
                ["", "d", 2, "", "duplicate", 7],
                [-1, "a", " 4", "", "invalid"],
                [-1, "a", 1, "", "bad id", "07"],
                [-1, "a", 1, "2024-02-30 12:34:56", "bad date", 8],
                [-1, "e", 4, "", "duplicate", 7],
                [-1, "e", 5, "", "duplicate", 7],
                [],
            ],
        }
        for name, records in rows.items():
            with (self.source / name).open("w", newline="", encoding="utf-8-sig") as file:
                csv.writer(file).writerows(records)
        self.db = storage.connect(":memory:")
        self.addCleanup(self.db.close)
        migrate.populate(self.db, self.source)

    def test_independent_reconciliation(self):
        with patch.object(migrate, "populate", side_effect=AssertionError), \
                patch.object(migrate, "number", side_effect=AssertionError):
            result = audit_import.audit(self.db, self.source)
        self.assertEqual(result, dict(audit_group_totals=2, audit_user_totals=3,
                                      audit_unrouted_votes=3, audit_unknown_users=4,
                                      audit_archived_rows=26))

        self.assertEqual(self.db.execute("""
            SELECT source_row,chat_id FROM votes LEFT JOIN polls ON poll_ref=polls.id
            WHERE source_row IN (8,9) ORDER BY source_row""").fetchall(), [(8, -1), (9, None)])

    def test_optional_historical_groups(self):
        (self.source / "registered_groups.csv").unlink()
        db = storage.connect(":memory:")
        self.addCleanup(db.close)
        migrate.populate(db, self.source)
        self.assertEqual(audit_import.audit(db, self.source)["audit_archived_rows"], 23)
        self.assertEqual(set(db.execute("SELECT chat_id FROM groups")), {(-1,), (-2,)})

    def test_wrong_assignments_and_corrupt_archive(self):
        for statement in (
            "UPDATE votes SET user_id=11 WHERE source_row=1",
            "UPDATE votes SET option=5-option WHERE source_row IN (1,2)",
            "UPDATE votes SET user_id=12 WHERE source_row=3",
            "UPDATE votes SET poll_ref=(SELECT poll_ref FROM votes WHERE source_row=6) WHERE source_row=7",
            "DELETE FROM groups WHERE chat_id=-4",
            "UPDATE polls SET chat_id=-1 WHERE poll_id='c'",
            "UPDATE polls SET message_id=1 WHERE active=1",
            "UPDATE legacy_rows SET raw_json='[]' WHERE source_row=1",
            "UPDATE legacy_rows SET status='ok' WHERE status='duplicate_vote'",
            "UPDATE legacy_files SET sha256='broken'",
            "DELETE FROM votes WHERE source_row=1",
        ):
            with self.subTest(statement=statement):
                self.db.execute(statement)
                with self.assertRaises(ValueError):
                    audit_import.audit(self.db, self.source)
                self.db.rollback()

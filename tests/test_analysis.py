import unittest
from unittest.mock import patch

from krapollibot import analysis


@patch("krapollibot.analysis.read_poll_answers")
class AnalysisTests(unittest.TestCase):
    def test_first_positive_per_poll_uses_time(self, read):
        read.return_value = [
            ["1", "a", "0", "2026-01-01 07:00:00", "zero"],
            ["1", "a", "5", "2026-01-01 14:00:00", "late"],
            ["1", "a", "2", "2026-01-01 08:00:00", "early"],
            ["1", "b", "3", "2026-01-02 10:00:00", "second"],
            ["1", "c", "0", "2026-01-03 11:00:00", "zero"],
            ["2", "a", "1", "2026-01-01 06:00:00", "other"],
        ]
        self.assertEqual(analysis.calculate_average_first_non_zero(1), 2.5)
        self.assertEqual(analysis.calculate_average_time_first_non_zero(1), "9:00:00")

    def test_latest_five_uses_full_timestamp(self, read):
        read.return_value = [
            ["1", "b", "5", "2026-02-01 01:00:00", "latest", "42"],
            ["1", "a", "5", "2026-01-31 23:00:00", "older"],
            ["2", "b", "5", "2026-02-02 01:00:00", "other"],
        ]
        self.assertEqual(analysis.last_5_krapula(1), ("2026-02-01 01:00:00", "latest", 42))

    def test_personal_stats_require_user_id(self, read):
        read.return_value = [
            ["1", "a", "5", "2026-01-01 12:00:00", "name"],
            ["1", "b", "2", "2026-01-02 12:00:00", "name", "7"],
            ["1", "c", "4", "2026-01-03 12:00:00", "new", "7"],
            ["1", "d", "5", "2026-01-04 12:00:00", "name", "8"],
        ]
        self.assertEqual(analysis.calculate_average_option_for_user(1, 7, "name"), (3, 2))
        self.assertEqual(analysis.calculate_score_streak(1, 7), (2, ["2026-01-02", "2026-01-03"]))

    def test_imported_votes_count_without_inventing_times(self, read):
        read.return_value = [
            ["1", "a", "5", "", "name", "7"],
            ["1", "b", "3", "null", "name", "7"],
        ]
        self.assertEqual(analysis.calculate_average_option_for_user(1, 7), (4, 2))
        self.assertIsNone(analysis.calculate_average_first_non_zero(1))
        self.assertIsNone(analysis.calculate_average_time_first_non_zero(1))
        self.assertEqual(analysis.last_5_krapula(1), (None, None, None))
        self.assertEqual(analysis.calculate_score_streak(1, 7), (None, None))

    def test_no_valid_answers(self, read):
        read.return_value = [[], ["1"], ["1", "a", "5", "invalid", "name", "7"]]
        for option in ("bad", "-1", "6"):
            read.return_value.append(["1", "a", option, "2026-01-01 12:00:00", "name", "7"])
        self.assertEqual(analysis.get_poll_answers_by_chat(1), {})
        self.assertIsNone(analysis.calculate_average_first_non_zero(1))
        self.assertIsNone(analysis.calculate_average_time_first_non_zero(1))
        self.assertEqual(analysis.last_5_krapula(1), (None, None, None))
        self.assertEqual(analysis.calculate_average_option_for_user(1, 7), (None, None))
        self.assertEqual(analysis.calculate_score_streak(1, 7), (None, None))

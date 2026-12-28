from contextlib import closing
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest, TimedOut

from krapollibot import storage as db
from krapollibot import lifecycle as jobs


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(db, "DB_PATH", Path(directory.name) / "test.sqlite"))
        with closing(db.connect(db.DB_PATH)) as conn, conn:
            db.initialize(conn)
        self.enterContext(patch.object(jobs, "_legacy_due", set()))
        self.bot = AsyncMock()
        self.bot.send_poll.return_value = SimpleNamespace(
            message_id=9, poll=SimpleNamespace(id="new"))
        self.now = datetime(2026, 12, 28, 10, tzinfo=jobs.HELSINKI)
        self.enterContext(patch.object(jobs, "datetime")).now.return_value = self.now

    async def test_failed_close_retained_and_retried(self):
        db.record_poll(1, 3, "old", "2026-12-27")
        db.record_poll(2, 4, "other", "2026-12-27")

        async def fail_one(chat_id, message_id):
            if chat_id == 1:
                raise TimedOut()

        self.bot.stop_poll.side_effect = fail_one
        with self.assertLogs(jobs.log):
            await jobs.reconcile(self.bot, now=self.now)
        self.assertEqual(db.active_polls(), {1: (3, "2026-12-27")})
        self.bot.send_poll.assert_not_awaited()
        self.bot.stop_poll.side_effect = None
        await jobs.reconcile(self.bot, now=self.now)
        self.assertEqual(db.active_polls(), {})
        self.bot.send_poll.assert_not_awaited()

    async def test_legacy_poll_waits_for_next_boundary(self):
        db.record_poll(1, 3, "legacy", "")
        for hour in (7, 8, 10, 11):
            await jobs.reconcile(self.bot, now=self.now.replace(hour=hour))
            self.assertEqual(db.active_polls(), {1: (3, "")})
            self.bot.stop_poll.assert_not_awaited()
        self.assertFalse(await jobs.request_poll(self.bot, 1))
        await jobs.reconcile(self.bot, previous=self.now, now=self.now.replace(day=29, hour=8))
        self.bot.send_poll.assert_not_awaited()
        self.bot.stop_poll.assert_awaited_once_with(chat_id=1, message_id=3)

    async def test_maintenance_never_posts(self):
        db.record_poll(1, 3, "old", "2026-12-27")
        await jobs.reconcile(self.bot, now=self.now.replace(hour=8))
        await jobs.reconcile(self.bot, previous=self.now, now=self.now.replace(day=29, hour=8))
        self.bot.send_poll.assert_not_awaited()
        self.assertEqual(db.active_polls(), {})

    async def test_manual_request_keeps_old_mapping_and_blocks_duplicate(self):
        db.record_poll(1, 3, "old", "2026-12-27")
        self.bot.stop_poll.side_effect = TimedOut()
        with self.assertRaises(TimedOut):
            await jobs.request_poll(self.bot, 1)
        self.bot.send_poll.assert_not_awaited()
        self.bot.stop_poll.side_effect = None
        self.assertTrue(await jobs.request_poll(self.bot, 1))
        self.assertFalse(await jobs.request_poll(self.bot, 1))
        self.assertEqual(db.get_chat_id_from_poll_id("old"), 1)
        self.assertEqual(db.get_chat_id_from_poll_id("new"), 1)

    def test_poll_day_changes_at_eight(self):
        self.assertEqual(jobs.poll_day(self.now.replace(hour=7, minute=59)), "2026-12-27")
        self.assertEqual(jobs.poll_day(self.now.replace(hour=8)), "2026-12-28")

    async def test_timeout_blocks_automatic_and_manual_replacement(self):

        seen = []

        async def timeout(**kwargs):
            seen.append(db.pending_publications())
            raise TimedOut()

        self.bot.send_poll.side_effect = timeout
        with self.assertRaises(jobs.PublicationUncertain):
            await jobs.request_poll(self.bot, 1)
        self.assertEqual(seen, [{1: "2026-12-28"}])
        self.assertEqual(db.pending_publications(), {1: "2026-12-28"})
        await jobs.reconcile(self.bot, now=self.now)
        await jobs.reconcile(self.bot, previous=self.now, now=self.now.replace(day=29, hour=8))
        with self.assertRaises(jobs.PublicationUncertain):
            await jobs.request_poll(self.bot, 1)
        self.bot.send_poll.assert_awaited_once()

    async def test_record_failure_blocks_retry_but_other_groups_continue(self):
        with patch.object(jobs, "record_poll", side_effect=OSError("disk full")):
            with self.assertRaises(jobs.PublicationUncertain):
                await jobs.request_poll(self.bot, 1)
        with self.assertRaises(jobs.PublicationUncertain):
            await jobs.request_poll(self.bot, 1)
        self.assertTrue(await jobs.request_poll(self.bot, 2))
        self.assertEqual(self.bot.send_poll.await_count, 2)
        self.assertEqual(db.pending_publications(), {1: "2026-12-28"})
        self.assertEqual(db.active_polls(), {2: (9, "2026-12-28")})

    async def test_blocked_chat_keeps_active_poll(self):
        db.record_poll(1, 3, "old", "2026-12-27")
        self.assertFalse(db.begin_publication(1, "2026-12-28"))
        self.enterContext(patch.object(jobs, "pending_publications", return_value={1: "2026-12-28"}))
        await jobs.reconcile(self.bot, now=self.now)
        with self.assertRaises(jobs.PublicationUncertain):
            await jobs.request_poll(self.bot, 1, force=True)
        self.bot.stop_poll.assert_not_awaited()
        self.bot.send_poll.assert_not_awaited()

    async def test_rejection_can_retry(self):
        self.bot.send_poll.side_effect = BadRequest("rejected")
        with self.assertRaises(BadRequest):
            await jobs.request_poll(self.bot, 1)
        self.assertEqual(db.pending_publications(), {})
        self.bot.send_poll.side_effect = None
        await jobs.reconcile(self.bot, now=self.now)
        self.bot.send_poll.assert_awaited_once()
        self.assertTrue(await jobs.request_poll(self.bot, 1))
        self.assertEqual(self.bot.send_poll.await_count, 2)
        self.assertEqual(db.pending_publications(), {})
        self.assertEqual(db.active_polls(), {1: (9, "2026-12-28")})

    async def test_skipped_boundary_retries_legacy_close_after_restart(self):
        db.record_poll(1, 3, "legacy", "")
        self.bot.stop_poll.side_effect = TimedOut()
        with self.assertLogs(jobs.log):
            await jobs.reconcile(self.bot, previous=self.now.replace(hour=7, minute=59),
                                 now=self.now.replace(hour=8, minute=1))
        self.assertEqual(db.legacy_due(), {1})
        self.bot.send_poll.assert_not_awaited()
        jobs._legacy_due.clear()
        self.bot.stop_poll.side_effect = None
        await jobs.reconcile(self.bot, now=self.now)
        self.assertEqual(db.legacy_due(), set())
        self.assertEqual(self.bot.stop_poll.await_count, 2)
        self.bot.send_poll.assert_not_awaited()

    async def test_force_replaces_today_only_after_successful_close(self):
        db.record_poll(1, 3, "today", "2026-12-28")
        self.assertFalse(await jobs.request_poll(self.bot, 1))
        self.bot.stop_poll.assert_not_awaited()
        self.bot.stop_poll.side_effect = TimedOut()
        with self.assertRaises(TimedOut):
            await jobs.request_poll(self.bot, 1, force=True)
        self.bot.send_poll.assert_not_awaited()
        self.assertEqual(db.active_polls(), {1: (3, "2026-12-28")})
        self.bot.stop_poll.side_effect = None
        self.assertTrue(await jobs.request_poll(self.bot, 1, force=True))
        self.bot.send_poll.assert_awaited_once()
        self.assertEqual(db.active_polls(), {1: (9, "2026-12-28")})

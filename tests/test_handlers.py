import inspect
import os
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch

from telegram import PollAnswer, User
from telegram.error import TelegramError

from krapollibot import app, handlers


def poll_answer(options, **voter):
    if "option_persistent_ids" in inspect.signature(PollAnswer).parameters:
        voter["option_persistent_ids"] = [f"option-{index}" for index in options]
    return PollAnswer("p", options, **voter)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"KRAPOLLI_NAMED_VOTES": "0"}))
        self.user = User(42, "Testi", False)
        self.context = SimpleNamespace(bot=AsyncMock())
        self.update = SimpleNamespace(
            message=None,
            effective_message=AsyncMock(),
            effective_user=self.user,
            effective_chat=SimpleNamespace(id=12, type="private"),
        )

    async def test_start_only_shows_instructions(self):
        with patch.object(handlers, "request_poll") as post:
            await handlers.start(self.update, self.context)
            post.assert_not_awaited()
        self.update.effective_message.reply_text.assert_awaited_once_with(
            "Luo päivän kysely komennolla /krapolli.")

    async def test_force_requires_admin(self):
        with patch.object(handlers, "request_poll") as post, patch.object(handlers, "is_admin") as admin:
            admin.return_value = False
            await handlers.force_poll(self.update, self.context)
            post.assert_not_awaited()
            admin.return_value = True
            await handlers.force_poll(self.update, self.context)
            post.assert_awaited_once_with(self.context.bot, 12, force=True)

    async def test_uncertain_publication_warns_user(self):
        with patch.object(handlers, "request_poll", side_effect=handlers.PublicationUncertain), \
                self.assertLogs(handlers.log):
            await handlers.post_krapolli(self.update, self.context)
        self.assertIn("estetty", self.update.effective_message.reply_text.call_args.args[0])

    async def test_chat_vote_ignored_and_unmapped_events_queued(self):
        with patch.object(handlers, "get_chat_id_from_poll_id", return_value=None) as lookup, \
             patch.object(handlers, "queue_vote") as queue, \
             patch.object(handlers, "store_poll_answer") as store:
            self.update.poll_answer = poll_answer([5], voter_chat=SimpleNamespace(id=-1))
            await handlers.log_poll_answer(self.update, self.context)
            lookup.assert_not_called()
            queue.assert_not_called()
            self.update.poll_answer = poll_answer([5], user=self.user)
            with self.assertLogs(handlers.log):
                await handlers.log_poll_answer(self.update, self.context)
                queue.assert_called_once_with("p", 42, 5, "", ANY)
                self.update.poll_answer = poll_answer([], user=self.user)
                await handlers.log_poll_answer(self.update, self.context)
                queue.assert_called_with("p", 42, None, "", ANY)
            store.assert_not_called()
            self.context.bot.send_message.assert_not_awaited()

    async def test_vote_without_username(self):
        self.update.poll_answer = poll_answer([5], user=self.user)
        with patch.object(handlers, "get_chat_id_from_poll_id", return_value=-12), \
             patch.object(handlers, "store_poll_answer") as store:
            await handlers.log_poll_answer(self.update, self.context)
            store.assert_called_once_with("p", -12, 5, ANY, "", 42)
            self.context.bot.send_message.assert_awaited_once_with(-12, "Testi selitä")

    async def test_vote_privacy(self):
        self.update.poll_answer = poll_answer([5], user=User(42, "Example", False, username="private"))
        with patch.object(handlers, "get_chat_id_from_poll_id", return_value=-12), \
                patch.object(handlers, "store_poll_answer") as store:
            await handlers.log_poll_answer(self.update, self.context)
            store.assert_called_once_with("p", -12, 5, ANY, "", 42)
            self.context.bot.send_message.assert_awaited_once_with(-12, "@private selitä")
            with patch.dict(os.environ, {"KRAPOLLI_NAMED_VOTES": "1"}):
                await handlers.log_poll_answer(self.update, self.context)
                self.context.bot.send_message.assert_awaited_with(-12, "@private selitä")

    async def test_latest_five_looks_up_unsaved_username(self):
        stamp = "2026-01-02 12:00:00"
        lookup = self.context.bot.get_chat_member
        lookup.return_value.user.username = "example"
        with patch.object(handlers, "last_5_krapula", return_value=(stamp, "", 42)):
            await handlers.last_mega_krapula(self.update, self.context)
            lookup.assert_awaited_once_with(12, 42)
            reply = self.update.effective_message.reply_text
            reply.assert_awaited_once_with(f"Viimeisin 5 krapula oli käyttäjältä example ajassa {stamp}")
            lookup.side_effect = TelegramError("Unavailable")
            await handlers.last_mega_krapula(self.update, self.context)
            reply.assert_awaited_with(f"Viimeisin 5 krapula oli käyttäjältä tuntematon ajassa {stamp}")

    async def test_retraction(self):
        self.update.poll_answer = poll_answer([], user=self.user)
        with patch.object(handlers, "get_chat_id_from_poll_id", return_value=-12), \
             patch.object(handlers, "delete_poll_answer") as delete, \
             patch.object(handlers, "store_poll_answer") as store:
            await handlers.log_poll_answer(self.update, self.context)
            delete.assert_called_once_with("p", -12, 42)
            store.assert_not_called()

    def test_missing_database_stops_startup_before_telegram(self):
        with patch.object(app, "require_database", side_effect=RuntimeError), \
             patch.object(app.Application, "builder") as builder:
            with self.assertRaises(RuntimeError):
                app.main()
            builder.assert_not_called()

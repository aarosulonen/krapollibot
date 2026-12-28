"""Serialize manual publication and scheduled closure in a single bot process."""
import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram.error import BadRequest, ChatMigrated, Forbidden, InvalidToken, RetryAfter, TelegramError

from .storage import (
    active_polls, begin_publication, cancel_publication, close_poll, legacy_due,
    mark_legacy_due, pending_publications, record_poll,
)

HELSINKI = ZoneInfo("Europe/Helsinki")

log = logging.getLogger(__name__)
_lock = asyncio.Lock()
_legacy_due = set()


class PublicationUncertain(RuntimeError):
    """A poll may be live without a local mapping. Manual recovery is required."""


def poll_day(now):
    return (now - timedelta(hours=8)).date().isoformat()


async def _close(bot, chat, polls):
    message_id, _ = polls[chat]
    try:
        await bot.stop_poll(chat_id=chat, message_id=message_id)
    except BadRequest as error:
        if not any(reason in str(error).lower() for reason in
                   ("poll has already been closed", "poll is closed",
                    "message to stop not found", "poll has already been stopped")):
            raise
    close_poll(chat, message_id)


async def _publish(bot, chat, day):
    if not begin_publication(chat, day):
        raise PublicationUncertain(chat)
    try:
        message = await bot.send_poll(
            chat_id=chat, question="Krapolli", is_anonymous=False,
            options=["0", "1", "2", "3", "4", "5 (selitä)"])
    except (BadRequest, ChatMigrated, Forbidden, InvalidToken, RetryAfter):
        try:
            cancel_publication(chat)
        except Exception as error:
            raise PublicationUncertain(chat) from error
        raise
    except Exception as error:
        raise PublicationUncertain(chat) from error
    try:
        record_poll(chat, message.message_id, message.poll.id, day)
    except Exception as error:
        raise PublicationUncertain(chat) from error
    try:
        await bot.pin_chat_message(chat, message.message_id, disable_notification=True)
    except TelegramError:
        log.warning("Could not pin poll", exc_info=True)


async def request_poll(bot, chat, *, force=False):
    async with _lock:
        day = poll_day(datetime.now(HELSINKI))
        polls = active_polls()
        if chat in pending_publications():
            raise PublicationUncertain(chat)
        if chat in polls:
            if not force and not ("" < polls[chat][1] < day or chat in legacy_due()):
                return False
            await _close(bot, chat, polls)
        await _publish(bot, chat, day)
        return True


async def reconcile(bot, *, now=None, previous=None):
    """Close expired polls without publishing replacements."""
    async with _lock:
        now = now or datetime.now(HELSINKI)
        day = poll_day(now)
        boundary = previous is not None and poll_day(previous) < day
        polls = active_polls()
        blocked = pending_publications()
        due = legacy_due()
        # A late startup alone gives no evidence about an undated poll's age.
        legacy = {chat for chat, (_, posted) in polls.items() if not posted}
        _legacy_due.intersection_update(legacy)
        if boundary:
            _legacy_due.update(legacy)
        # Persist before the first network call, retaining failed writes for retry.
        for chat in _legacy_due - due:
            try:
                mark_legacy_due(chat, polls[chat][0])
                due.add(chat)
            except Exception:
                log.exception("Could not save legacy closure for chat %s", chat)
        for chat, (_, posted) in polls.items():
            if chat in blocked:
                continue
            try:
                if chat in due or "" < posted < day:
                    await _close(bot, chat, polls)
            except Exception:
                log.exception("Poll maintenance failed for chat %s, retrying next minute", chat)

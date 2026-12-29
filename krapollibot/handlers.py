"""Telegram command and poll answer handlers."""

import datetime
import logging
import os
from pathlib import Path

from telegram import PollAnswer, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from .analysis import (
    calculate_average_option_for_user,
    calculate_average_time_first_non_zero,
    calculate_score_streak,
    last_5_krapula,
)
from .lifecycle import HELSINKI, PublicationUncertain, request_poll
from .safe_logging import Event
from .storage import delete_poll_answer, get_chat_id_from_poll_id, queue_vote, store_poll_answer

log = logging.getLogger(__name__)
MEDIA_DIR = Path(__file__).resolve().parent / "assets"


def username_storage_enabled():
    return os.environ.get("KRAPOLLI_NAMED_VOTES") == "1"


async def is_admin(update: Update) -> bool:
    chat = update.effective_chat
    user = update.effective_user

    if chat is None or user is None:
        return False
    if chat.type == "private":
        return True
    try:
        chat_member = await chat.get_member(user.id)
    except TelegramError:
        return False

    return chat_member.status in ["administrator", "creator"]


async def current_time_tell(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    current_time = datetime.datetime.now(HELSINKI).strftime("%H:%M:%S")
    await update.effective_message.reply_text(f"The current time is {current_time}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("Luo päivän kysely komennolla /krapolli.")


async def post_krapolli(update, context, *, force=False):
    try:
        posted = await request_poll(context.bot, update.effective_chat.id, force=force)
    except PublicationUncertain:
        log.error(Event.PUBLICATION)
        await update.effective_message.reply_text(
            "Kyselyn julkaisu täytyy tarkistaa. Uudet julkaisut on estetty tarkistuksen ajaksi.")
        return
    except TelegramError:
        await update.effective_message.reply_text("Kyselyn päivitys epäonnistui. Yritä myöhemmin uudelleen.")
        return
    if not posted:
        await update.effective_message.reply_text("Krapolli postattiin jo tänään. 8.00 voi postaa uuden")


async def force_poll(update, context):
    if await is_admin(update):
        await post_krapolli(update, context, force=True)
    else:
        await update.effective_message.reply_text("What is bro doing")


async def log_poll_answer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    answer: PollAnswer = update.poll_answer
    user = answer.user
    if user is None or answer.voter_chat is not None:
        return
    timestamp = datetime.datetime.now(HELSINKI).strftime('%Y-%m-%d %H:%M:%S')
    option = answer.option_ids[0] if answer.option_ids else None
    username = (user.username or "") if username_storage_enabled() else ""
    chat_id = get_chat_id_from_poll_id(answer.poll_id)
    if chat_id is None:
        queue_vote(answer.poll_id, user.id, option, username, timestamp)
        log.warning(Event.UNROUTED)
        return
    if option is None:
        delete_poll_answer(answer.poll_id, chat_id, user.id)
        return
    store_poll_answer(answer.poll_id, chat_id, option, timestamp, username, user.id)
    if option == 5:
        name = f"@{user.username}" if user.username else user.full_name
        await context.bot.send_message(chat_id, f"{name} selitä")


async def help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with (MEDIA_DIR / "ilmeeni.jpg").open("rb") as photo:
        await update.effective_message.reply_photo(photo=photo)


async def goofy_ahh(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with (MEDIA_DIR / "goofy-ahh-sounds.mp3").open("rb") as audio:
        await update.effective_message.reply_audio(audio=audio)


async def average_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    average_first_time = calculate_average_time_first_non_zero(chat_id)
    if average_first_time:
        await update.effective_message.reply_text(f"Eka krapula hittaa keskimäärin {average_first_time}")
    else:
        await update.effective_message.reply_text("Krapuloista ei löytynyt aikaleimallisia vastauksia.")


async def personal_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if update.effective_user is None:
        return
    username = update.effective_user.username or update.effective_user.full_name
    user_id = update.effective_user.id
    average, count = calculate_average_option_for_user(chat_id, user_id, update.effective_user.username)
    if average:
        await update.effective_message.reply_text(f"Käyttäjän {username} keskiverto krapula on {average:.2f}\nHänellä on ollut krapula {count} kertaa.")
    else:
        await update.effective_message.reply_text(f"{username} on krapulaton")


async def last_mega_krapula(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    timestamp, username, user_id = last_5_krapula(chat_id)
    if timestamp:
        if not username and user_id:
            try:
                member = await context.bot.get_chat_member(chat_id, user_id)
                username = member.user.username
            except TelegramError:
                pass
        await update.effective_message.reply_text(
            f"Viimeisin 5 krapula oli käyttäjältä {username or 'tuntematon'} ajassa {timestamp}")
    else:
        await update.effective_message.reply_text("Vitosista ei löytynyt aikaleimallisia vastauksia.")


async def best_streak(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    if update.effective_user is None:
        return
    username = update.effective_user.username or update.effective_user.full_name
    user_id = update.effective_user.id
    streak, dates = calculate_score_streak(chat_id, user_id, update.effective_user.username)
    if streak == 1:
        await update.effective_message.reply_text(f"Käyttäjän {username} paras krapulaputki on {streak} päivä.")
    elif streak:
        await update.effective_message.reply_text(f"Käyttäjän {username} paras krapulaputki on {streak} päivää.\nKrapulaputki alkoi {dates[0]} ja päättyi {dates[-1]}")
    else:
        await update.effective_message.reply_text(f"Käyttäjältä {username} ei löytynyt päivättyjä krapulavastauksia.")

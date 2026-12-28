"""Application startup, command registration and maintenance task."""

import asyncio
import datetime

from telegram import Update
from telegram.ext import Application, CommandHandler, PollAnswerHandler, filters

from . import handlers
from .lifecycle import HELSINKI, reconcile
from .storage import require_database

# Hidden commands remain usable but are omitted from Telegram's command menu.
COMMANDS = (
    ("start", handlers.start, None),
    ("current_time", handlers.current_time_tell, None),
    ("krapolli", handlers.post_krapolli, "Postaa päivän krapolli"),
    ("help", handlers.help, "Näytä hauska kissa"),
    ("moro", handlers.goofy_ahh, "Goofy ahh"),
    ("eka_krapula", handlers.average_time, "Näytä keskimääräinen ensimmäinen krapula-aika"),
    ("meitsi", handlers.personal_stats, "Näytä henkilökohtaiset krapulatilastot"),
    ("force_poll", handlers.force_poll, "Sulje vanha ja luo uusi krapolli (ylläpitäjät)"),
    ("milloinviimeks5", handlers.last_mega_krapula, "Näytä viimeisin 5-tason krapula"),
    ("putki", handlers.best_streak, "Näytä paras krapulaputki"),
)


async def maintain_polls(application):
    previous = None
    while True:
        now = datetime.datetime.now(HELSINKI)
        try:
            await reconcile(application.bot, now=now, previous=previous)
            previous = now
        except Exception as error:
            await application.process_error(update=None, error=error)
        await asyncio.sleep(60 - datetime.datetime.now(HELSINKI).second)


async def stop_maintenance(application):
    task = application.bot_data.pop("maintenance", None)
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def initialize(application):
    commands = [(name, text) for name, _, text in COMMANDS if text]
    await application.bot.set_my_commands(commands)
    application.bot_data["maintenance"] = asyncio.create_task(maintain_polls(application))


def main():
    require_database()
    from bot_token import BOT_TOKEN

    application = (Application.builder().token(BOT_TOKEN).post_init(initialize)
                   .post_stop(stop_maintenance).build())
    for name, callback, _ in COMMANDS:
        application.add_handler(CommandHandler(name, callback, filters=filters.UpdateType.MESSAGE))
    application.add_handler(PollAnswerHandler(handlers.log_poll_answer))
    application.run_polling(allowed_updates=Update.ALL_TYPES)

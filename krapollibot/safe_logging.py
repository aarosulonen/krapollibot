"""Log only predefined bot events, never Telegram objects or exceptions."""

import logging
from enum import Enum


class Event(str, Enum):
    PUBLICATION = "Poll publication needs operator review. Run recovery.py list offline."
    UNROUTED = "Queued an unrouted poll event. Inspect with recovery.py list offline."
    PIN = "Could not pin poll."
    LEGACY = "Could not save legacy closure."
    MAINTENANCE = "Poll maintenance failed, retrying next minute."
    UPDATE = "Telegram update processing failed."
    BACKGROUND = "Telegram polling or background processing failed."
    TOKEN = "Telegram rejected the bot token. Check the configured credential."

    def __str__(self):
        return self.value


class EventFormatter(logging.Formatter):
    def format(self, record):
        # Even the default formatter appends exception text to a static message.
        message = record.msg.value if isinstance(record.msg, Event) else "Library error."
        return f"{record.levelname}: {message}"


def configure_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(EventFormatter())
    handler.addFilter(lambda record: isinstance(record.msg, Event) or record.levelno >= logging.ERROR)
    logging.basicConfig(level=logging.WARNING, handlers=[handler], force=True)
    # A library's own handlers run before the root handler.
    for logger in list(logging.root.manager.loggerDict.values()):
        if isinstance(logger, logging.Logger):
            logger.handlers.clear()
            logger.propagate = True

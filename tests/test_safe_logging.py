import logging
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telegram.error import InvalidToken

from krapollibot import app
from krapollibot.safe_logging import Event


class LoggingTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_errors_do_not_log_updates_or_exceptions(self):
        for error, expected in [(InvalidToken("synthetic-secret"), Event.TOKEN),
                                (ValueError("private"), Event.UPDATE)]:
            with self.assertLogs(app.__name__, logging.ERROR) as logs:
                await app.handle_error({"chat_id": 987654321}, SimpleNamespace(error=error))
            self.assertEqual(logs.output, [f"ERROR:{app.__name__}:{expected}"])

    def test_credential_failure_stops_before_building(self):
        def fail():
            raise RuntimeError("synthetic-secret")

        with patch.dict(sys.modules, {"krapollibot.credentials": SimpleNamespace(load_token=fail)}), \
             patch.object(app, "require_database"), patch.object(app, "configure_logging"), \
             patch.object(app.Application, "builder") as builder:
            with self.assertRaises(SystemExit) as caught:
                app.main()
            builder.assert_not_called()
            self.assertNotIn("synthetic-secret", str(caught.exception))
            self.assertTrue(caught.exception.__suppress_context__)

    def test_startup_errors_hide_token(self):
        credentials = SimpleNamespace(load_token=lambda: "synthetic-secret")
        with patch.dict(sys.modules, {"krapollibot.credentials": credentials}), \
             patch.object(app, "require_database"), patch.object(app, "configure_logging"), \
             patch.object(app.Application, "builder") as builder:
            for error in (InvalidToken("synthetic-secret"), ValueError("synthetic-secret")):
                builder.return_value.token.side_effect = error
                with self.assertRaises(SystemExit) as caught:
                    app.main()
                self.assertNotIn("synthetic-secret", str(caught.exception))
                self.assertTrue(caught.exception.__suppress_context__)

    def test_existing_handlers_and_tracebacks_are_sanitized(self):
        # Isolate process-wide logging changes from the test runner.
        result = subprocess.run([sys.executable, "-B", "-c", """
import logging
from krapollibot.safe_logging import configure_logging, Event
logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger("telegram.ext.Application")
logger.addHandler(logging.StreamHandler())
logger.propagate = False
configure_logging()
logging.getLogger("httpx").info("https://example.invalid/botsynthetic-secret")
try:
    raise ValueError("synthetic-secret")
except ValueError:
    logger.exception("Update %s", {"chat_id": 987654321})
    logging.warning(Event.PIN, exc_info=True)
"""], capture_output=True, text=True, check=True)
        self.assertEqual(result.stderr.splitlines(),
                         ["ERROR: Library error.", "WARNING: Could not pin poll."])

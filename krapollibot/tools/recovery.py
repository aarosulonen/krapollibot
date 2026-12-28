"""Offline recovery. Stop the bot and verify the actual Telegram state first."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile

from .. import storage


def backup(output):
    """Snapshot a stopped service, validate and publish without overwriting."""
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        target = Path(temp) / "snapshot.sqlite3"
        with closing(storage.connect()) as src, closing(storage.connect(target)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or dst.execute(
                    "PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("Backup integrity check failed")
        target.chmod(0o600)
        os.link(target, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check", help="offline integrity and startup checks without Telegram")
    commands.add_parser("backup").add_argument("--output", type=Path, required=True)
    commands.add_parser("list", help="show pending chat IDs and queued poll IDs locally")
    for action in ("attach", "not-sent", "closed"):
        cmd = commands.add_parser(action)
        cmd.add_argument("--chat", type=int, required=True)
        cmd.add_argument("--confirmed", required=True, action="store_true",
                         help="I checked this specific outcome in Telegram with the bot stopped")
        if action != "not-sent":
            cmd.add_argument("--poll", required=True)
        if action == "attach":
            cmd.add_argument("--message", type=int, required=True)
    args = parser.parse_args()
    try:
        storage.require_database()
        pending = storage.pending_publications()
        if args.action == "backup":
            backup(args.output)
            return
        if args.action == "check":
            with closing(storage.connect()) as db:
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
                        "PRAGMA foreign_key_check").fetchone():
                    raise RuntimeError("Database integrity check failed")
                queued = db.execute("SELECT count(*) FROM unrouted_votes").fetchone()[0]
            print("active",
                  len(storage.active_polls()), "pending", len(pending), "queued", queued)
            if pending or queued:
                raise RuntimeError("Review outstanding events before cutover")
            return
        if args.action == "list":
            for chat, day in pending.items():
                print("pending chat", chat, "day", day)
            with closing(storage.connect()) as db:
                for poll, count in db.execute(
                        "SELECT poll_id,count(*) FROM unrouted_votes GROUP BY poll_id"):
                    print("unrouted poll", repr(poll), "events", count)
            return
        if not args.chat or (args.action != "not-sent" and not args.poll.strip()):
            parser.error("Chat and poll identifiers must be valid")
        if args.action == "closed":
            storage.recover_closed_poll(args.chat, args.poll)
        elif args.chat not in pending:
            parser.error("No pending publication for that chat")
        elif args.action == "attach":
            if args.message <= 0:
                parser.error("Message ID must be positive")
            storage.record_poll(args.chat, args.message, args.poll, pending[args.chat], recovery=True)
        else:
            storage.cancel_publication(args.chat)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"Recovery failed: {exc}\n")


if __name__ == "__main__":
    main()

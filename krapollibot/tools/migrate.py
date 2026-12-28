"""Offline CSV import. Publish a new database only after an exact verification."""
import argparse
from collections import Counter
import re
from contextlib import closing
import csv
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile

from .. import storage
from .audit_import import audit

ANSWERS = "answers_data.csv"
GROUPS = "registered_groups.csv"
ACTIVE = "last_polls.csv"
MAPPING = "poll_id_to_chat_id.csv"
TABLES = ("legacy_files", "legacy_rows", "groups", "polls", "votes",
          "import_gate", "publication_intents", "unrouted_votes", "legacy_due")
OPTIONAL = (ACTIVE, MAPPING)
ARCHIVABLE = ("invalid_score", "missing_link")


def number(value):
    if not re.fullmatch(r"-?[1-9][0-9]{0,18}", value):
        return None
    n = int(value)
    return n if n and -(2**63) <= n < 2**63 else None


def valid_vote(row):
    return len(row) in (5, 6) and row[2] in ("0", "1", "2", "3", "4", "5")


def known_poll(value):
    return value.strip().lower() not in ("", "null", "none", "0")


def load_csv(db, source):
    db.execute("""CREATE TABLE legacy_files(
        filename TEXT PRIMARY KEY, sha256 TEXT, row_count INTEGER)""")
    db.execute("""CREATE TABLE legacy_rows(
        filename TEXT, source_row INTEGER, raw_json TEXT, status TEXT,
        PRIMARY KEY(filename, source_row))""")
    files = {}
    for name in (ANSWERS, GROUPS, ACTIVE, MAPPING):
        rows = files[name] = []
        if source is None:
            continue
        try:
            data = (source / name).read_bytes()
        except FileNotFoundError:
            if name == ANSWERS:
                raise
            continue
        rows.extend(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True))
        if name == ANSWERS and not rows:
            raise ValueError("Empty answers_data.csv. Use --empty for a new installation.")
        db.execute("INSERT INTO legacy_files VALUES(?,?,?)",
                   (name, hashlib.sha256(data).hexdigest(), len(rows)))
    return files


def assessment(db, source, allow_missing, allow_archived):
    files = dict(db.execute("SELECT filename,row_count FROM legacy_files"))
    missing = [name for name in OPTIONAL if source is not None and name not in files]
    issues = dict(db.execute("""SELECT status,count(*) FROM legacy_rows
                                WHERE status <> 'ok' GROUP BY status"""))
    warnings = {"unknown_user", "missing_poll"} | set(allow_archived).intersection(ARCHIVABLE)
    blockers = {key: count for key, count in issues.items() if key not in warnings}
    for name in missing:
        if name not in allow_missing:
            blockers["missing_" + name] = 1
    usable = db.execute("""SELECT count(*) FROM votes v JOIN polls p ON v.poll_ref=p.id
                            WHERE p.chat_id IS NOT NULL""").fetchone()[0]
    if source is not None and not usable:
        blockers["no_usable_votes"] = 1
    return dict(source_rows=files, missing_files=missing, issues=issues,
                unresolved=sum(issues.values()), usable_votes=usable,
                blockers=blockers, ready=not blockers)


def valid_message(row):
    return len(row) in (2, 3) and number(row[0]) and (number(row[1]) or 0) > 0


def voter(row):
    uid = number(row[5]) if len(row) == 6 else None
    return uid if uid and uid > 0 else None


def populate(db, source, allow_missing=(), allow_archived=()):
    storage.initialize(db)
    files = load_csv(db, source)

    def archive(name, index, row, status="ok"):
        db.execute("INSERT INTO legacy_rows VALUES(?,?,?,?)",
                   (name, index, json.dumps(row, ensure_ascii=False), status))

    def group(chat):
        db.execute("INSERT OR IGNORE INTO groups(chat_id) VALUES(?)", (chat,))

    for index, row in enumerate(files[GROUPS], 1):
        if len(row) == 1 and (chat := number(row[0])):
            group(chat)
            archive(GROUPS, index, row)
        else:
            archive(GROUPS, index, row, "invalid_group")

    # Collect contradictory evidence before attributing any vote to a chat.
    chats = {}
    for name, pos in ((MAPPING, 0), (ANSWERS, 1)):
        for row in files[name]:
            if not (valid_vote(row) if name == ANSWERS else len(row) == 2):
                continue
            if known_poll(row[pos]) and (chat := number(row[1 - pos])):
                chats.setdefault(row[pos], set()).add(chat)
    refs = {}
    for poll, candidates in chats.items():
        chat = next(iter(candidates)) if len(candidates) == 1 else None
        if chat:
            group(chat)
        refs[poll] = db.execute("INSERT INTO polls(poll_id,chat_id) VALUES(?,?)",
                                (poll, chat)).lastrowid

    for index, row in enumerate(files[MAPPING], 1):
        status = "invalid_mapping"
        if len(row) == 2 and known_poll(row[0]) and number(row[1]):
            status = "ok" if len(chats[row[0]]) == 1 else "chat_conflict"
        archive(MAPPING, index, row, status)

    active = Counter(row[0] for row in files[ACTIVE] if valid_message(row))
    for index, row in enumerate(files[ACTIVE], 1):
        if not valid_message(row):
            archive(ACTIVE, index, row, "invalid_message")
            continue
        if active[row[0]] > 1:
            archive(ACTIVE, index, row, "duplicate_active")
            continue
        chat = number(row[0])
        group(chat)
        day = row[2] if len(row) == 3 and row[2] else None
        if day:
            try:
                day = date.fromisoformat(day).isoformat()
            except ValueError:
                day = None
        db.execute("INSERT INTO polls(chat_id,message_id,day,active) VALUES(?,?,?,1)",
                   (chat, int(row[1]), day))
        archive(ACTIVE, index, row, "unlinked_active")

    counts = Counter((row[1], voter(row)) for row in files[ANSWERS]
                     if valid_vote(row) and number(row[0]) and known_poll(row[1]) and voter(row))
    for index, row in enumerate(files[ANSWERS], 1):
        if not valid_vote(row):
            archive(ANSWERS, index, row, "invalid_score" if len(row) in (5, 6) else "invalid_vote")
            continue
        chat, poll, option, stamp, username = row[:5]
        uid = voter(row)
        if number(chat) and counts[poll, uid] > 1:
            archive(ANSWERS, index, row, "duplicate_vote")
            continue
        status = "ok" if uid else "unknown_user"
        stamp = stamp.strip()
        if stamp.lower() in ("", "null"):
            stamp = None
        else:
            try:
                parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
                if parsed.isoformat(sep=" ") != stamp:
                    raise ValueError
            except ValueError:
                stamp = None
                status = "invalid_timestamp"
        if not uid and len(row) == 6 and row[5].lower() not in ("", "0", "null", "none"):
            status = "invalid_user"
        chat = number(chat)
        ref = None
        if not chat:
            status = "missing_link"
        elif not known_poll(poll):
            # Preserve the group without asserting that two rows share a poll.
            group(chat)
            ref = db.execute("INSERT INTO polls(chat_id) VALUES(?)", (chat,)).lastrowid
            if status in ("ok", "unknown_user"):
                status = "missing_poll"
        else:
            ref = refs[poll]
            if len(chats[poll]) > 1:
                status = "chat_conflict"
        db.execute("""INSERT INTO votes(poll_ref,user_id,username,option,answered_at,source_row)
                      VALUES(?,?,?,?,?,?)""", (ref, uid, username, int(option), stamp, index))
        archive(ANSWERS, index, row, status)
    ready = assessment(db, source, allow_missing, allow_archived)["ready"]
    db.execute("INSERT INTO import_gate VALUES(1,?)", (int(ready),))
    db.commit()


def verify(path, source, allow_missing=(), allow_archived=()):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db, \
            closing(storage.connect(":memory:")) as expected:
        populate(expected, source, allow_missing, allow_archived)
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or \
                db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Database integrity check failed")
        if db.execute("PRAGMA user_version").fetchone() != expected.execute("PRAGMA user_version").fetchone():
            raise ValueError("Database schema version mismatch")
        schema = "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY name"
        if db.execute(schema).fetchall() != expected.execute(schema).fetchall():
            raise ValueError("Database schema mismatch")
        for table in TABLES:
            order = "1" if table == "groups" else "1,2"
            query = f"SELECT * FROM {table} ORDER BY {order}"
            if db.execute(query).fetchall() != expected.execute(query).fetchall():
                raise ValueError(f"Verification failed for {table}")
        report = {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
                  for name in TABLES}
        report.update(assessment(db, source, allow_missing, allow_archived))
        if source is not None:
            report.update(audit(db, source))
        report["unknown_users"] = db.execute("SELECT count(*) FROM votes WHERE user_id IS NULL").fetchone()[0]
        report["undated_votes"] = db.execute("SELECT count(*) FROM votes WHERE answered_at IS NULL").fetchone()[0]
        return report


def migrate(source, output, allow_missing=(), allow_archived=()):
    if output.exists():
        raise FileExistsError(f"Output already exists: {output}")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        path = Path(temp) / "new.sqlite"
        with closing(storage.connect(path)) as db:
            populate(db, source, allow_missing, allow_archived)
        path.chmod(0o600)
        report = verify(path, source, allow_missing, allow_archived)
        os.link(path, output)  # Atomic publication, fails if another writer won.
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--source", type=Path)
    mode.add_argument("--empty", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--allow-missing", choices=OPTIONAL, action="append", default=[])
    parser.add_argument("--allow-archived", choices=ARCHIVABLE, action="append", default=[])
    args = parser.parse_args()
    try:
        options = dict(allow_missing=args.allow_missing, allow_archived=args.allow_archived)
        report = (verify(args.output, args.source, **options) if args.verify
                  else migrate(args.source, args.output, **options))
    except (OSError, sqlite3.Error, ValueError, csv.Error) as error:
        parser.exit(1, f"Migration failed: {error}\n")
    print(json.dumps(report, sort_keys=True))
    if not report["ready"]:
        parser.exit(2, "Blocked candidate. Resolve blockers and migrate to a new output.\n")


if __name__ == "__main__":
    main()

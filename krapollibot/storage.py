"""SQLite storage. Only explicit initialization may create a database."""

import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from pathlib import Path

DATA_DIR = Path(os.environ.get("KRAPOLLI_DATA_DIR") or Path(__file__).resolve().parents[1])
DB_PATH = DATA_DIR / "krapolli.sqlite3"
SCHEMA_VERSION = 2


def connect(path=None):
    """Allow creation at an explicit path for initialization and migration."""
    if path == ":memory:":
        conn = sqlite3.connect(path)
    else:
        target = DB_PATH if path is None else Path(path)
        if path is not None:
            try:
                fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(fd)
        try:
            mode = target.lstat().st_mode
        except OSError as exc:
            raise sqlite3.OperationalError("Cannot inspect database file") from exc
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise RuntimeError(f"Database must be a regular, owner-only file (chmod 600): {target}")
        conn = sqlite3.connect(target.resolve().as_uri() + "?mode=rw", uri=True)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def initialize(conn):
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute("""
        CREATE TABLE groups (
            chat_id INTEGER PRIMARY KEY
        )
    """)
    conn.execute("""
        CREATE TABLE polls (
            id INTEGER PRIMARY KEY,
            poll_id TEXT UNIQUE,
            chat_id INTEGER,
            message_id INTEGER,
            day TEXT,
            active INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1))
        )
    """)
    conn.execute("CREATE UNIQUE INDEX active_chat ON polls(chat_id) WHERE active = 1")
    conn.execute("CREATE INDEX polls_by_chat ON polls(chat_id)")
    conn.execute("""
        CREATE TABLE votes (
            id INTEGER PRIMARY KEY,
            poll_ref INTEGER REFERENCES polls(id),
            user_id INTEGER CHECK (user_id > 0),
            username TEXT,
            option INTEGER NOT NULL CHECK (option BETWEEN 0 AND 5),
            answered_at TEXT,
            source_row INTEGER UNIQUE,
            UNIQUE (poll_ref, user_id)
        )
    """)
    conn.execute("""CREATE TABLE import_gate(
        id INTEGER PRIMARY KEY CHECK(id=1), ready INTEGER NOT NULL CHECK(ready IN (0,1)))""")
    conn.execute("""CREATE TABLE publication_intents(
        chat_id INTEGER PRIMARY KEY, day TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE legacy_due(
        chat_id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL)""")
    conn.execute("""CREATE TABLE unrouted_votes(
        id INTEGER PRIMARY KEY, poll_id TEXT NOT NULL, user_id INTEGER NOT NULL CHECK(user_id>0),
        option INTEGER CHECK(option BETWEEN 0 AND 5), username TEXT, received_at TEXT NOT NULL)""")
    conn.execute("CREATE INDEX queued_poll ON unrouted_votes(poll_id, id)")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextmanager
def _database():
    with closing(connect()) as conn, conn:
        yield conn


def require_database():
    try:
        with _database() as conn:
            if conn.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
                raise RuntimeError(f"Unsupported database version in {DB_PATH}")
            if conn.execute("SELECT ready FROM import_gate WHERE id=1").fetchone() != (1,):
                raise RuntimeError("Migration blocked. Review the offline verification report.")
            conn.execute("SELECT chat_id, day FROM publication_intents LIMIT 0")
            conn.execute("SELECT chat_id, message_id FROM legacy_due LIMIT 0")
            conn.execute("SELECT id,poll_id,user_id,option,username,received_at FROM unrouted_votes LIMIT 0")
            conn.execute("SELECT chat_id FROM groups LIMIT 0")
            conn.execute("SELECT id, poll_id, chat_id, message_id, day, active FROM polls LIMIT 0")
            conn.execute("""
                SELECT id, poll_ref, user_id, username, option, answered_at, source_row
                FROM votes LIMIT 0
            """)
    except sqlite3.Error as exc:
        raise RuntimeError(f"Cannot use {DB_PATH}. Initialize or migrate the database first.") from exc


def active_polls():
    with _database() as conn:
        rows = conn.execute("SELECT chat_id, message_id, day FROM polls WHERE active = 1")
        return {chat: (message, day or "") for chat, message, day in rows}


def begin_publication(chat_id, day):
    # Commit the reservation before any network call, including on first startup.
    with _database() as conn:
        return bool(conn.execute("""
            INSERT OR IGNORE INTO publication_intents(chat_id, day)
            SELECT ?, ? WHERE NOT EXISTS (
                SELECT 1 FROM polls WHERE chat_id=? AND active=1
            )
        """, (chat_id, day, chat_id)).rowcount)


def pending_publications():
    with _database() as conn:
        return dict(conn.execute("SELECT chat_id,day FROM publication_intents"))


def cancel_publication(chat_id):
    with _database() as conn:
        return conn.execute("DELETE FROM publication_intents WHERE chat_id=?", (chat_id,)).rowcount


def legacy_due():
    with _database() as conn:
        return {chat for chat, in conn.execute(
            "SELECT chat_id FROM legacy_due JOIN polls USING(chat_id,message_id) WHERE active=1")}


def mark_legacy_due(chat_id, message_id):
    with _database() as conn:
        conn.execute("INSERT OR REPLACE INTO legacy_due VALUES(?,?)", (chat_id, message_id))


def queue_vote(poll_id, user_id, option, username, received_at):
    """NULL option is a retraction. Preserve arrival order, including edits."""
    with _database() as conn:
        conn.execute("""
            INSERT INTO unrouted_votes(poll_id,user_id,option,username,received_at)
            VALUES(?,?,?,?,?)
        """, (poll_id, user_id, option, username, received_at))


def _replay(conn, poll_id, ref):
    events = conn.execute("""
        SELECT user_id,option,username,received_at FROM unrouted_votes
        WHERE poll_id=? ORDER BY id
    """, (poll_id,))
    for user, option, name, stamp in events:
        if option is None:
            conn.execute("DELETE FROM votes WHERE poll_ref=? AND user_id=?", (ref, user))
        else:
            conn.execute("""
                INSERT INTO votes(poll_ref,user_id,option,username,answered_at)
                VALUES(?,?,?,?,?) ON CONFLICT(poll_ref,user_id) DO UPDATE SET
                    option=excluded.option,username=excluded.username,answered_at=excluded.answered_at
            """, (ref, user, option, name, stamp))
    conn.execute("DELETE FROM unrouted_votes WHERE poll_id=?", (poll_id,))


def record_poll(chat_id, message_id, poll_id, day, *, recovery=False):
    with _database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if recovery:
            intent = conn.execute("SELECT day FROM publication_intents WHERE chat_id=?", (chat_id,)).fetchone()
            if intent != (day,):
                raise ValueError("No matching publication intent")
        conn.execute("INSERT OR IGNORE INTO groups(chat_id) VALUES (?)", (chat_id,))
        ref = conn.execute("""
            INSERT INTO polls(chat_id, message_id, poll_id, day, active)
            VALUES (?, ?, ?, ?, 1)
        """, (chat_id, message_id, poll_id, day)).lastrowid
        _replay(conn, poll_id, ref)
        conn.execute("DELETE FROM publication_intents WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM legacy_due WHERE chat_id=?", (chat_id,))


def recover_closed_poll(chat_id, poll_id):
    """Offline operator verified this unknown historical poll belongs to chat_id."""
    with _database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM unrouted_votes WHERE poll_id=?", (poll_id,)).fetchone():
            raise ValueError("No queued events for this poll")
        conn.execute("INSERT OR IGNORE INTO groups(chat_id) VALUES (?)", (chat_id,))
        ref = conn.execute("INSERT INTO polls(chat_id,poll_id) VALUES (?,?)",
                           (chat_id, poll_id)).lastrowid
        _replay(conn, poll_id, ref)


def close_poll(chat_id, message_id):
    with _database() as conn:
        conn.execute("DELETE FROM legacy_due WHERE chat_id=? AND message_id=?", (chat_id, message_id))
        conn.execute("""
            UPDATE polls SET active = 0 WHERE chat_id = ? AND message_id = ? AND active = 1
        """, (chat_id, message_id))


def get_chat_id_from_poll_id(poll_id):
    with _database() as conn:
        row = conn.execute("SELECT chat_id FROM polls WHERE poll_id = ?", (poll_id,)).fetchone()
        return row[0] if row else None


def store_poll_answer(poll_id, chat_id, chosen_option, answer_timestamp, username, user_id):
    with _database() as conn:
        result = conn.execute("""
            INSERT INTO votes(poll_ref, user_id, username, option, answered_at)
            SELECT id, ?, ?, ?, ? FROM polls WHERE poll_id = ? AND chat_id = ?
            ON CONFLICT(poll_ref, user_id) DO UPDATE SET
                username = excluded.username,
                option = excluded.option,
                answered_at = excluded.answered_at
        """, (int(user_id or 0) or None, username, chosen_option, answer_timestamp, poll_id, chat_id))
        if not result.rowcount:
            raise ValueError("Unknown poll for this chat")


def delete_poll_answer(poll_id, chat_id, user_id):
    if not int(user_id or 0):
        return
    with _database() as conn:
        conn.execute("""
            DELETE FROM votes WHERE user_id = ? AND poll_ref = (
                SELECT id FROM polls WHERE poll_id = ? AND chat_id = ?
            )
        """, (user_id, poll_id, chat_id))


def read_poll_answers(chat_id, user_id=None):
    with _database() as conn:
        rows = conn.execute("""
            SELECT p.chat_id, p.poll_id, v.option, v.answered_at, v.username, v.user_id
            FROM polls p JOIN votes v ON v.poll_ref = p.id
            WHERE p.chat_id = ? AND (? IS NULL OR v.user_id = ?) ORDER BY v.id
        """, (chat_id, user_id, user_id))
        return [["" if field is None else str(field) for field in row] for row in rows]

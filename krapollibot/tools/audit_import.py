"""Reconcile the legacy CSVs with SQLite without running the importer.

Stream records into temporary relations. Resolve ownership with grouped SQL
over all source evidence, independently of insertion order or generated IDs.
"""
import csv
from datetime import date, datetime
import hashlib
import json
import re

ANSWERS = "answers_data.csv"
GROUPS = "registered_groups.csv"
ACTIVE = "last_polls.csv"
ROUTES = "poll_id_to_chat_id.csv"


def _id(value, positive=False):
    if len(value) <= 20 and re.fullmatch(r"-?[1-9][0-9]*", value):
        n = int(value)
        if (1 if positive else -2**63) <= n < 2**63:
            return n
    return None


def _poll(value):
    return None if value.strip().lower() in {"", "0", "none", "null"} else value


def _stage(db, name, i, row):
    if name == GROUPS:
        if len(row) == 1 and (chat := _id(row[0])):
            db.execute("INSERT OR IGNORE INTO historical_groups VALUES(?)", (chat,))
            return "ok"
        return "invalid_group"
    if name == ACTIVE:
        if len(row) not in (2, 3) or not _id(row[0]) or not _id(row[1], True):
            return "invalid_message"
        try:
            day = date.fromisoformat(row[2]).isoformat() if len(row) == 3 else None
        except ValueError:
            day = None
        db.execute("INSERT INTO messages VALUES(?,?,?,?)", (i, int(row[0]), int(row[1]), day))
        return None
    if name == ROUTES:
        if len(row) != 2 or not _poll(row[0]) or not _id(row[1]):
            return "invalid_mapping"
        db.execute("INSERT INTO mappings VALUES(?,?,?)", (i, row[0], int(row[1])))
        return None

    if len(row) not in (5, 6):
        return "invalid_vote"
    chat, poll, option, stamp, username = row[:5]
    if not re.fullmatch("[0-5]", option):
        return "invalid_score"
    raw_uid = row[5] if len(row) == 6 else ""
    uid = _id(raw_uid, True)
    invalid_uid = uid is None and raw_uid.lower() not in ("", "0", "null", "none")
    stamp = stamp.strip()
    invalid_stamp = False
    if stamp.lower() in ("", "null"):
        stamp = None
    else:
        try:
            if datetime.fromisoformat(stamp).isoformat(" ") != stamp or len(stamp) != 19:
                raise ValueError
        except ValueError:
            stamp = None
            invalid_stamp = True
    db.execute("INSERT INTO answers VALUES(?,?,?,?,?,?,?,?,?)",
               (i, _id(chat), _poll(poll), int(option), stamp, username, uid,
                invalid_uid, invalid_stamp))
    return None


def _archive(db, source):
    files = {}
    total = 0
    for name in (ANSWERS, GROUPS, ACTIVE, ROUTES):
        path = source / name
        if name != ANSWERS and not path.exists():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as binary:
            for chunk in iter(lambda: binary.read(65536), b""):
                digest.update(chunk)
        records = db.execute("""SELECT source_row,raw_json,status FROM legacy_rows
                                WHERE filename=? ORDER BY source_row""", (name,))
        count = 0
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for count, row in enumerate(csv.reader(stream, strict=True), 1):
                saved = next(records, None)
                if not saved or saved[0] != count or json.loads(saved[1]) != row:
                    raise ValueError(f"Archive mismatch in {name} row {count}")
                status = _stage(db, name, count, row)
                if status is not None and saved[2] != status:
                    raise ValueError(f"Classification mismatch in {name} row {count}")
        files[name] = (digest.hexdigest(), count)
        total += count
    actual = {f: (h, n) for f, h, n in db.execute("SELECT filename,sha256,row_count FROM legacy_files")}
    if actual != files or db.execute("SELECT count(*) FROM legacy_rows").fetchone()[0] != total:
        raise ValueError("Source manifest or archive size mismatch")
    return total


def _compare(db, label, expected, actual):
    # Include multiplicity even for repeated anonymous polls and NULL owners.
    for left, right in ((expected, actual), (actual, expected)):
        if db.execute(f"SELECT * FROM ({left}) EXCEPT SELECT * FROM ({right}) LIMIT 1").fetchone():
            raise ValueError(f"Independent audit failed for {label}")


def audit(db, source):
    db.execute("SAVEPOINT audit_import")
    try:
        return _audit(db, source)
    finally:
        db.execute("ROLLBACK TO audit_import")
        db.execute("RELEASE audit_import")


def _audit(db, source):
    for definition in ("historical_groups(chat PRIMARY KEY)", "messages(i,chat,msg,day)",
                       "mappings(i,poll,chat)",
                       "answers(i,chat,poll,score,stamp,name,uid,bad_uid,bad_time)"):
        db.execute("CREATE TEMP TABLE " + definition)
    total = _archive(db, source)
    db.execute("""CREATE TEMP TABLE routes AS
        SELECT poll, CASE WHEN min(chat)=max(chat) THEN min(chat) END AS owner
        FROM (SELECT poll,chat FROM mappings UNION ALL
              SELECT poll,chat FROM answers WHERE poll IS NOT NULL AND chat IS NOT NULL)
        GROUP BY poll""")
    db.execute("CREATE UNIQUE INDEX temp.by_poll ON routes(poll)")
    db.execute("""CREATE TEMP TABLE classified AS
        SELECT a.*, CASE WHEN chat IS NULL THEN NULL WHEN poll IS NULL THEN chat
                         ELSE owner END AS destination,
            CASE WHEN chat IS NULL THEN 'missing_link'
                 WHEN uid IS NOT NULL AND poll IS NOT NULL
                      AND count(chat) OVER (PARTITION BY poll,uid)>1 THEN 'duplicate_vote'
                 WHEN poll IS NOT NULL AND owner IS NULL THEN 'chat_conflict'
                 WHEN bad_uid THEN 'invalid_user'
                 WHEN bad_time THEN 'invalid_timestamp'
                 WHEN poll IS NULL THEN 'missing_poll'
                 WHEN uid IS NULL THEN 'unknown_user' ELSE 'ok' END AS reason
        FROM answers a LEFT JOIN routes USING(poll)""")
    db.execute("""CREATE TEMP TABLE activity AS
        SELECT *, count(*) OVER (PARTITION BY chat) AS copies FROM messages""")
    for filename, query in (
        (ANSWERS, "SELECT i,reason FROM classified"),
        (ROUTES, """SELECT i,CASE WHEN owner IS NULL THEN 'chat_conflict' ELSE 'ok' END
                    FROM mappings JOIN routes USING(poll)"""),
        (ACTIVE, """SELECT i,CASE WHEN copies=1 THEN 'unlinked_active' ELSE 'duplicate_active' END
                    FROM activity"""),
    ):
        if db.execute(f"""WITH expected(i,reason) AS ({query})
            SELECT 1 FROM expected JOIN legacy_rows ON source_row=i
            WHERE filename=? AND status IS NOT reason LIMIT 1""", (filename,)).fetchone():
            raise ValueError(f"Classification mismatch in {filename}")

    db.execute("""CREATE TEMP VIEW accepted AS
                  SELECT * FROM classified WHERE reason <> 'duplicate_vote'""")
    _compare(db, "groups", """
        SELECT chat FROM (
            SELECT chat FROM historical_groups UNION SELECT chat FROM activity WHERE copies=1
            UNION SELECT owner FROM routes WHERE owner IS NOT NULL
            UNION SELECT destination FROM accepted WHERE destination IS NOT NULL)""",
        "SELECT chat_id FROM groups")
    _compare(db, "poll routing", """
        SELECT poll,owner,NULL,NULL,0,1 FROM routes
        UNION ALL SELECT NULL,chat,msg,day,1,1 FROM activity WHERE copies=1
        UNION ALL SELECT NULL,chat,NULL,NULL,0,count(*) FROM accepted
            WHERE poll IS NULL AND chat IS NOT NULL GROUP BY chat""",
        """SELECT poll_id,chat_id,message_id,day,active,count(*) FROM polls
           GROUP BY poll_id,chat_id,message_id,day,active""")
    db.execute("""CREATE TEMP VIEW observed AS
        SELECT source_row AS i, p.chat_id AS destination, p.poll_id AS poll,
               v.user_id AS uid, username AS name, option AS score, answered_at AS stamp,
               v.poll_ref AS ref, p.active FROM votes v LEFT JOIN polls p ON p.id=v.poll_ref""")
    _compare(db, "vote ownership", """
        SELECT i,destination,CASE WHEN chat IS NOT NULL THEN poll END,uid,name,score,stamp,
               chat IS NOT NULL FROM accepted""",
        "SELECT i,destination,poll,uid,name,score,stamp,ref IS NOT NULL FROM observed")
    if db.execute("""SELECT 1 FROM observed WHERE ref IS NOT NULL AND poll IS NULL
                     GROUP BY ref HAVING count(*)<>1 OR max(active)<>0 LIMIT 1""").fetchone():
        raise ValueError("Invalid anonymous poll assignment")

    report = {"audit_archived_rows": total}
    histogram = ",".join(f"sum(score={n})" for n in range(6))
    for label, keys, condition in (
        ("group", "destination", "destination IS NOT NULL"),
        ("user", "destination,uid", "destination IS NOT NULL AND uid IS NOT NULL"),
    ):
        query = (f"SELECT {keys},count(*),sum(score),{histogram} FROM {{}} "
                 f"WHERE {condition} GROUP BY {keys}")
        _compare(db, label, query.format("accepted"), query.format("observed"))
        report[f"audit_{label}_totals"] = db.execute(
            f"SELECT count(*) FROM ({query.format('accepted')})").fetchone()[0]
    report["audit_unrouted_votes"], report["audit_unknown_users"] = db.execute(
        "SELECT count(*)-count(destination),count(*)-count(uid) FROM accepted").fetchone()
    return report

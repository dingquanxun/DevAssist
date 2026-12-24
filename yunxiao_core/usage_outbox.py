"""Transactional checkpoints for a single destination. No network calls in this module."""

import json

from . import task_usage
from .usage_wire import MAX_BATCH, encode_turn


DAY_MS = 86_400_000


def reset(db):
    for table in ("upload_queue", "upload_receipts", "upload_problems", "upload_discovery"):
        db.execute("DELETE FROM " + table)
    db.execute("""UPDATE upload_progress SET failures=0,last_audit_ms=0,unsynced=0,
                  record_floor=(SELECT COALESCE(MAX(rowid),0) FROM turns)""")


def recover(db, config):
    """Read late completions, then repair gaps from the durable local turn ledger."""
    missing = 0
    sessions = db.execute("""SELECT session FROM sessions JOIN items ON item=items.key
                             WHERE scope=?""", (config["scope"],)).fetchall()
    for row in sessions:
        try:
            task_usage._sync(db, row["session"])
        except (OSError, ValueError):
            missing += 1
    db.execute("UPDATE upload_progress SET unsynced=?", (missing,))
    # Do not rely on a global timestamp cursor. Different chats finish out of order.
    records = db.execute("""SELECT t.session,t.turn,t.data FROM turns t
        JOIN items i ON i.key=t.item WHERE i.scope=?
        AND t.rowid>(SELECT record_floor FROM upload_progress)
        AND NOT EXISTS (SELECT 1 FROM upload_queue q WHERE q.session=t.session AND q.turn=t.turn)
        AND NOT EXISTS (SELECT 1 FROM upload_receipts r WHERE r.session=t.session AND r.turn=t.turn)""",
        (config["scope"],))
    for row in records:
        started = json.loads(row["data"]).get("startedAtMs")
        if isinstance(started, int) and started >= config["since_ms"]:
            db.execute("INSERT OR IGNORE INTO upload_queue VALUES (?,?)", (row["session"], row["turn"]))


def batch(db, link, now):
    return db.execute("""SELECT i.id,i.number,i.scope,t.session,t.turn,t.data,
        t.rowid > c.context_floor AS share_context, c.context_since_ms
        FROM upload_queue q JOIN turns t USING(session,turn) JOIN items i ON i.key=t.item
        JOIN upload_config c ON c.scope=i.scope
        LEFT JOIN upload_problems p ON q.session=p.session AND q.turn=p.turn
        WHERE c.link=? AND (p.retry_ms IS NULL OR p.retry_ms<=?) ORDER BY q.rowid LIMIT ?""",
        (link, now, MAX_BATCH)).fetchall()


def acknowledge(link, rows, now):
    # Commit the receipts and queue removals together, and only for the same account.
    with task_usage._connect() as db:
        if not db.execute("UPDATE upload_config SET last_sync_ms=?,last_error=NULL,retry_ms=0 WHERE link=?",
                          (now, link)).rowcount:
            return 0
        db.execute("UPDATE upload_progress SET failures=0")
        sent = 0
        for row in rows:
            key = (row["session"], row["turn"])
            db.execute("INSERT OR REPLACE INTO upload_receipts VALUES (?,?,?,?)",
                       (*key, encode_turn(row)["eventId"], now))
            db.execute("DELETE FROM upload_problems WHERE session=? AND turn=?", key)
            sent += db.execute("DELETE FROM upload_queue WHERE session=? AND turn=?", key).rowcount
        return sent


def defer_one(link, row, now):
    # A permanent conflict must not prevent subsequent valid turns from being delivered.
    with task_usage._connect() as db:
        db.execute("""INSERT OR REPLACE INTO upload_problems
            SELECT q.session,q.turn,?,? FROM upload_queue q JOIN upload_config c ON c.link=?
            WHERE q.session=? AND q.turn=?""",
            ("计量字段无效或与服务端冲突，已暂缓并保留。", now + 3600000, link,
             row["session"], row["turn"]))


def failure(link, reason, now):
    with task_usage._connect() as db:
        attempts = db.execute("SELECT failures FROM upload_progress").fetchone()[0]
        interval = min(60_000 * (2 ** min(attempts, 6)), 3_600_000)
        if db.execute("UPDATE upload_config SET last_error=?,retry_ms=? WHERE link=?",
                      (reason, now + interval, link)).rowcount:
            db.execute("UPDATE upload_progress SET failures=failures+1")


def due_receipts(db, link, now):
    return [r[0] for r in db.execute("""SELECT event FROM upload_receipts,upload_config
        WHERE link=? AND checked_ms<=? ORDER BY checked_ms,event LIMIT ?""", (link, now-DAY_MS, MAX_BATCH))]


def reconcile_receipts(link, requested, known, now):
    if (not isinstance(known, list) or not all(isinstance(k, str) for k in known)
            or len(set(known)) != len(known) or not set(known).issubset(requested)):
        raise RuntimeError("用量对账回执无效，保留本机记录。")
    with task_usage._connect() as db:
        if not db.execute("SELECT 1 FROM upload_config WHERE link=?", (link,)).fetchone():
            return
        for key in requested:
            if key in known:
                db.execute("UPDATE upload_receipts SET checked_ms=? WHERE event=?", (now, key))
            else:
                db.execute("""INSERT OR IGNORE INTO upload_queue
                    SELECT session,turn FROM upload_receipts WHERE event=? AND checked_ms<=?""",
                    (key, now-DAY_MS))
                db.execute("DELETE FROM upload_receipts WHERE event=? AND checked_ms<=?", (key, now-DAY_MS))
        db.execute("UPDATE upload_progress SET last_audit_ms=?,failures=0", (now,))
        db.execute("UPDATE upload_config SET retry_ms=0,last_error=NULL WHERE link=?", (link,))

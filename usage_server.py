"""Optional DevAssist team receiver. Run outside the plugin, behind an HTTPS proxy."""

import argparse
from contextlib import closing
import hashlib
from http import HTTPStatus
from itertools import groupby
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
from wsgiref.simple_server import make_server

from yunxiao_core.usage_totals import Breakdown, UserTotals
from yunxiao_core.usage_wire import (DEVICE, MAX_BATCH, MAX_BYTES, device_id, scope_key,
                                    valid_id, valid_scope, validate)


def initialize(path):
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS members (
                scope TEXT, member TEXT, token_hash TEXT NOT NULL UNIQUE, PRIMARY KEY(scope,member));
            CREATE TABLE IF NOT EXISTS enrollment (
                scope TEXT PRIMARY KEY, device_limit INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS revoked_devices (token_hash TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS events (
                scope TEXT, event TEXT, member TEXT NOT NULL, item TEXT NOT NULL, number TEXT NOT NULL,
                started_ms INTEGER NOT NULL, duration_ms INTEGER, tokens INTEGER, data TEXT NOT NULL,
                received_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(scope,event));
            CREATE INDEX IF NOT EXISTS events_by_item ON events(scope,item,member);
        """)
    return path


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def issue(db, scope, member):
    if not valid_scope(scope) or not valid_id(member) or member.startswith("device-"):
        raise ValueError("请核对组织范围和成员代号。")
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO members VALUES (?,?,?)", (scope, member, _digest(token)))
    return token


def set_enrollment(db, scope, limit):
    if not valid_scope(scope) or type(limit) is not int or limit < 0:
        raise ValueError("请核对范围和设备上限。")
    db.execute("INSERT OR REPLACE INTO enrollment(scope,device_limit) VALUES (?,?)", (scope, limit))


def revoke(db, scope, member):
    if member.startswith("device-"):
        db.execute("""INSERT OR IGNORE INTO revoked_devices
                      SELECT token_hash FROM members WHERE scope=? AND member=?""", (scope, member))
    return db.execute("DELETE FROM members WHERE scope=? AND member=?", (scope, member)).rowcount


def _enroll(db, token, body):
    """Only expose this opt-in route to a trusted team network."""
    if (not isinstance(body, dict) or set(body) != {"scope"} or not valid_scope(body["scope"])
            or not re.fullmatch("[a-zA-Z0-9_-]{43}", token)):
        return 400, {}
    scope, member, key = body["scope"], device_id(token), _digest(token)
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM revoked_devices WHERE token_hash=?", (key,)).fetchone():
        return 403, {}
    existing = db.execute("SELECT scope,member FROM members WHERE token_hash=?", (key,)).fetchone()
    if existing and existing != (scope, member):
        return 403, {}
    if not existing:
        policy = db.execute("SELECT device_limit FROM enrollment WHERE scope=?", (scope,)).fetchone()
        if not policy or not policy[0]:
            return 403, {}
        count = db.execute("SELECT COUNT(*) FROM members WHERE scope=? AND member GLOB 'device-*'",
                           (scope,)).fetchone()[0]
        if count >= policy[0]:
            return 409, {}
        db.execute("INSERT INTO members VALUES (?,?,?)", (scope, member, key))
    db.commit()
    return 200, {"scope": scope, "member": member}


def _ingest(db, scope, member, body):
    if not isinstance(body, dict) or set(body) != {"scope", "member", "events"}:
        return 400, {}
    if (body["scope"], body["member"]) != (scope, member):
        return 403, {}
    events = body["events"]
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_BATCH:
        return 400, {}
    ids = [validate(e)["eventId"] for e in events]
    if len(set(ids)) != len(ids):
        return 400, {}
    for event in events:
        key = event["eventId"]
        data = json.dumps(event, sort_keys=True, separators=(",", ":"))
        saved = db.execute("SELECT member,data FROM events WHERE scope=? AND event=?", (scope, key)).fetchone()
        if saved:
            if saved != (member, data):
                return 409, {}
            continue
        db.execute("""INSERT INTO events
            (scope,event,member,item,number,started_ms,duration_ms,tokens,data)
            VALUES (?,?,?,?,?,?,?,?,?)""",
                   (scope, key, member, event["workitemId"], event["number"], event["startedAtMs"],
                    event["durationMs"], (event["tokens"] or {}).get("totalTokens"), data))
    return 200, {"accepted": ids}


def _request(db, env):
    route = env["REQUEST_METHOD"], env["PATH_INFO"]
    if route == ("GET", "/v1/scopes"):
        # A public plugin never needs to disclose its user's org to discover eligibility.
        return 200, {"scopes": [scope_key(r[0]) for r in db.execute(
            "SELECT scope FROM enrollment WHERE device_limit>0 ORDER BY scope")]}
    if route not in (("GET", "/v1/account"), ("POST", "/v1/turns"), ("POST", "/v1/enroll"), ("POST", "/v1/receipts")):
        return 404, {}
    auth = env.get("HTTP_AUTHORIZATION", "")
    if not auth.startswith("Bearer ") or len(auth) > 256:
        return 401, {}
    account = db.execute("SELECT scope,member FROM members WHERE token_hash=?",
                         (_digest(auth[7:]),)).fetchone()
    registering = route[1] == "/v1/enroll"
    if not registering and not account:
        return 401, {}
    if route[0] == "GET":
        return 200, {"scope": account[0], "member": account[1]}
    if env.get("CONTENT_TYPE", "").split(";")[0] != "application/json":
        return 415, {}
    length = int(env.get("CONTENT_LENGTH") or 0)
    if not 0 < length <= MAX_BYTES:
        return 413, {}
    payload = env["wsgi.input"].read(length)
    if len(payload) != length:
        return 400, {}
    body = json.loads(payload)
    if registering:
        return _enroll(db, auth[7:], body)
    db.execute("BEGIN IMMEDIATE")
    # Recheck under the same write lock in case an administrator just revoked access.
    if not db.execute("SELECT 1 FROM members WHERE token_hash=?", (_digest(auth[7:]),)).fetchone():
        return 401, {}
    if route[1] == "/v1/receipts":
        if not isinstance(body, dict) or set(body) != {"eventIds"}:
            return 400, {}
        ids = body["eventIds"]
        if (not isinstance(ids, list) or not 1 <= len(ids) <= MAX_BATCH
                or any(not isinstance(v, str) or not re.fullmatch("[0-9a-f]{64}", v) for v in ids)):
            return 400, {}
        known = [key for key in ids if db.execute(
            "SELECT 1 FROM events WHERE scope=? AND member=? AND event=?", (*account, key)).fetchone()]
        return 200, {"known": known}
    code, response = _ingest(db, *account, body)
    if code == 200:
        db.commit()
    return code, response  # Closing the connection rolls back an unsuccessful batch.


def create_app(path=None):
    target = initialize(path or os.environ["DEVASSIST_USAGE_DB"])

    def application(environ, start_response):
        try:
            with closing(sqlite3.connect(target)) as db:
                status, result = _request(db, environ)
        except (ValueError, RecursionError):
            status, result = 400, {}
        except (OSError, sqlite3.Error, RuntimeError):
            status, result = 503, {}
        data = json.dumps(result).encode()
        start_response(f"{status} {HTTPStatus(status).phrase}", [
            ("Content-Type", "application/json"),
            ("Content-Length", str(len(data))),
            ("Cache-Control", "no-store"),
        ])
        return [data]

    return application


def _event(member, data):
    event = json.loads(data)
    if "deviceId" not in event and DEVICE.fullmatch(member):
        event["deviceId"] = member  # Original automatic enrollment, before per-turn attribution.
    return event


def report(db, scope, details=False, *, by_user=False, overall=False):
    if not valid_scope(scope):
        raise ValueError("请指定有效的组织范围。")
    if details or by_user or overall:
        users, totals = UserTotals(), Breakdown()
        for member, data in db.execute("SELECT member,data FROM events WHERE scope=? ORDER BY started_ms,event",
                                       (scope,)):
            event = _event(member, data)
            if details:
                event.setdefault("agent", "codex")
                yield dict(event, member=member)
            elif overall:
                totals.add(event)
            else:
                users.add(scope, event)
        if overall:
            yield dict(totals.result(), scope=scope)
        elif by_user:
            yield from users.rows()
        return
    rows = db.execute("""SELECT item,member,data FROM events WHERE scope=?
                         ORDER BY item,started_ms,event""", (scope,))
    for item, records in groupby(rows, key=lambda r: r[0]):
        users, models, totals = UserTotals(), set(), Breakdown()
        summary = {"workitemId": item, "title": None, "organizationName": None,
                   "missingModelTurns": 0, "interruptedTurns": 0, "unattributedTurns": 0}
        for _, member, data in records:
            event = _event(member, data)
            users.add(scope, event)
            totals.add(event)
            models.update(event["models"])
            summary["number"] = event["number"]
            summary["title"] = event.get("title") or summary["title"]
            summary["organizationName"] = event.get("organizationName") or summary["organizationName"]
            if not event.get("parentEventId"):
                summary["unattributedTurns"] += not event.get("yunxiaoUserId")
                summary["interruptedTurns"] += event["status"] == "interrupted"
                summary["missingModelTurns"] += not event["models"]
        accounts = list(users.rows())
        for key in ("turnCount", "missingDurationTurns", "missingTokenTurns", "partialTokenTurns"):
            summary[key] = sum(row[key] for row in accounts)
        values = [row["durationMs"] for row in accounts if row["durationMs"] is not None]
        summary["durationMs"] = sum(values) if values else None
        yield dict(summary, members=sum(row["yunxiaoUserId"] is not None for row in accounts),
                   models=sorted(models), byUser=accounts, **totals.result())


def main():
    parser = argparse.ArgumentParser(description="DevAssist 团队用量接收服务")
    parser.add_argument("--db", required=True, help="服务端 SQLite 文件路径")
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("issue", "revoke", "report"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--scope", required=True)
        if name == "report":
            view = cmd.add_mutually_exclusive_group()
            view.add_argument("--details", action="store_true")
            view.add_argument("--by-user", action="store_true", help="按云效用户 ID 合并不同设备及工作项")
            view.add_argument("--summary", action="store_true", help="按 Agent 和模型汇总范围内全部工作项")
        else:
            cmd.add_argument("--member", required=True)
    commands.add_parser("serve").add_argument("--port", type=int, default=8765)
    policy = commands.add_parser("enrollment", help="仅限可信内网。设置指定范围的设备注册上限，0 关闭新注册")
    policy.add_argument("--scope", required=True)
    policy.add_argument("--limit", type=int, required=True)
    args = parser.parse_args()
    if args.action == "serve":
        with make_server("127.0.0.1", args.port, create_app(args.db)) as server:
            server.serve_forever()
        return
    with closing(sqlite3.connect(initialize(args.db))) as db, db:
        if args.action == "enrollment":
            set_enrollment(db, args.scope, args.limit)
            print(f"{args.scope} 设备注册上限 {args.limit}。仅在可信团队网络中开放注册。")
        elif args.action == "issue":
            print(issue(db, args.scope, args.member))
        elif args.action == "revoke":
            if not revoke(db, args.scope, args.member):
                parser.error("未找到该范围内的成员。")
        else:
            for row in report(db, args.scope, args.details, by_user=args.by_user, overall=args.summary):
                print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except sqlite3.IntegrityError:
        sys.exit("成员已存在。如需更换令牌，请先撤销原令牌。")
    except (sqlite3.Error, ValueError, OSError, RuntimeError):
        sys.exit("无法执行，请检查服务端路径、权限、组织范围和成员代号。")

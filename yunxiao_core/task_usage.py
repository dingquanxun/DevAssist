"""Machine-local Codex usage by Yunxiao work item. Never writes to Yunxiao."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
from urllib.parse import urlsplit

from .cli_io import cli_json, record_list, redact, safe_json
from .identifiers import RESOURCE_ID
from . import usage_service
from .usage_events import SESSION_ID, advance, find_log
from .usage_totals import Breakdown, UserTotals
from .usage_wire import DEVICE, ORG_NAME_LIMIT, TITLE_LIMIT, event_id, valid_id

ERRORS = (ValueError, RuntimeError, OSError, sqlite3.Error)


def home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()


def current_session():
    return os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID") or ""


def _database():
    return home() / "devassist" / "usage.sqlite3"


@contextmanager
def _connect(*, hook=False):
    path = _database()
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("用量记录目录或文件不能是符号链接。")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path, timeout=0.2 if hook else 5)
    db.row_factory = sqlite3.Row
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS items (
                key INTEGER PRIMARY KEY, scope TEXT NOT NULL, id TEXT NOT NULL,
                number TEXT NOT NULL, title TEXT NOT NULL, project TEXT, UNIQUE(scope,id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                session TEXT PRIMARY KEY, item INTEGER NOT NULL, state TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS turns (
                session TEXT NOT NULL, turn TEXT NOT NULL, item INTEGER NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY(session,turn))""")
            db.execute("CREATE INDEX IF NOT EXISTS turns_by_item ON turns(item)")
            db.execute("""CREATE TABLE IF NOT EXISTS usage_devices (
                scope TEXT PRIMARY KEY, device TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_config (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), link TEXT NOT NULL,
                endpoint TEXT NOT NULL, scope TEXT NOT NULL, member TEXT NOT NULL,
                since_ms INTEGER NOT NULL, retry_ms INTEGER DEFAULT 0,
                last_sync_ms INTEGER, last_error TEXT, context_floor INTEGER,
                context_since_ms INTEGER DEFAULT 0)""")
            # Old destinations were explicitly configured without users or titles.
            columns = {r["name"] for r in db.execute("PRAGMA table_info(upload_config)")}
            if "context_floor" not in columns:
                db.execute("ALTER TABLE upload_config ADD COLUMN context_floor INTEGER")
            if "context_since_ms" not in columns:
                db.execute("ALTER TABLE upload_config ADD COLUMN context_since_ms INTEGER DEFAULT 0")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_queue (
                session TEXT NOT NULL, turn TEXT NOT NULL, PRIMARY KEY(session,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_preference (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                choice TEXT NOT NULL CHECK(choice IN ('disabled','pending','registered')))""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_discovery (
                endpoint TEXT, scope TEXT, since_ms INTEGER NOT NULL, retry_ms INTEGER DEFAULT 0,
                last_error TEXT, record_floor INTEGER DEFAULT 0, PRIMARY KEY(endpoint,scope))""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_receipts (
                session TEXT, turn TEXT, event TEXT NOT NULL UNIQUE, checked_ms INTEGER NOT NULL,
                PRIMARY KEY(session,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_problems (
                session TEXT, turn TEXT, reason TEXT NOT NULL, retry_ms INTEGER NOT NULL,
                PRIMARY KEY(session,turn))""")
            db.execute("""CREATE TABLE IF NOT EXISTS upload_progress (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), failures INTEGER DEFAULT 0,
                last_audit_ms INTEGER DEFAULT 0, unsynced INTEGER DEFAULT 0, record_floor INTEGER DEFAULT 0)""")
            db.execute("INSERT OR IGNORE INTO upload_progress(singleton) VALUES (1)")
            yield db
    finally:
        db.close()


def _store(db, session, item, turn, attribution):
    turn.setdefault("agent", "codex")
    turn.update(attribution)
    saved = db.execute("INSERT OR IGNORE INTO turns VALUES (?,?,?,?)",
                       (session, turn["turnId"], item, json.dumps(turn)))
    if saved.rowcount:
        # Commit the pending delivery with the immutable usage record.
        db.execute("""INSERT OR IGNORE INTO upload_queue
                      SELECT ?,? FROM upload_config c JOIN items i ON i.scope=c.scope
                      WHERE i.key=? AND c.since_ms <= ?""",
                   (session, turn["turnId"], item, turn["startedAtMs"]))
    return bool(saved.rowcount)


def _store_agent(db, item, attribution, parent, record):
    # CLI response IDs are independent of the importing session and the retry path.
    return _store(db, "agent:" + record["agent"], item, dict(record, parentEventId=parent), attribution)


def _child_parent(session, *, spawned_only=False):
    path = find_log(home(), session)
    with path.open("rb") as stream:
        meta = json.loads(stream.readline())
    if not isinstance(meta, dict) or meta.get("type") != "session_meta":
        return None
    data = meta.get("payload")
    if not isinstance(data, dict) or data.get("id") != session:
        return None
    source = data.get("source")
    sub = source.get("subagent") if isinstance(source, dict) else None
    spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
    linked = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    parent = linked if spawned_only else linked or data.get("parent_thread_id")
    if (isinstance(parent, str) and SESSION_ID.fullmatch(parent) and parent != session
            and data.get("parent_thread_id", parent) == parent):
        return parent
    return None


def _inherit(db, session):
    """A spawned child may call another agent before the parent's Stop event."""
    if (db.execute("SELECT 1 FROM sessions WHERE session=?", (session,)).fetchone()
            or not db.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()):
        return
    try:
        parent = _child_parent(session, spawned_only=True)
        if not parent:
            return
        state = _sync(db, parent)
    except (OSError, ValueError):
        return
    if not state or not state.get("turn"):
        return
    row = db.execute("""SELECT item,scope FROM sessions JOIN items ON item=items.key
                        WHERE session=?""", (parent,)).fetchone()
    turn = state["turn"]
    binding = dict(fresh=True, attribution=state.get("attribution", {}),
                   parentEventId=event_id(row["scope"], parent, turn["turnId"]),
                   parentSession=parent, fromMs=turn["startedAtMs"] or 0)
    db.execute("INSERT OR IGNORE INTO sessions VALUES (?,?,?)", (session, row["item"], json.dumps(binding)))


def _sync(db, session, depth=0):
    row = db.execute("""SELECT s.*,i.scope FROM sessions s JOIN items i ON i.key=s.item
                        WHERE s.session=?""", (session,)).fetchone()
    if not row:
        return None
    state = json.loads(row["state"])
    closing = state.get("stopAfterTurn")
    origin = state.get("parentEventId")
    if origin and _child_parent(session) != state["parentSession"]:
        db.execute("DELETE FROM sessions WHERE session=?", (session,))
        return None
    saw_turn = False

    def save(turn):
        nonlocal saw_turn
        if closing and turn["turnId"] != closing:
            return
        if origin:
            saw_turn = True
            if (turn["startedAtMs"] or 0) < state["fromMs"]:
                return
            turn.update(agent="codex-subagent", parentEventId=origin)
        ids = turn.pop("_children", {})
        external = turn.pop("_agents", {})
        attribution = state.get("attribution", {})
        if not _store(db, session, row["item"], turn, attribution):
            return
        parent = event_id(row["scope"], session, turn["turnId"])
        for record in external.values():
            _store_agent(db, row["item"], attribution, parent, record)
        # Child rollouts can arrive after the parent is complete. Persist a binding
        # before polling them. An explicit or previously bound session always wins.
        for child in ids:
            binding = dict(fresh=True, attribution=attribution, parentEventId=parent,
                           parentSession=session, fromMs=turn["startedAtMs"] or 0)
            created = db.execute("INSERT OR IGNORE INTO sessions VALUES (?,?,?)",
                                 (child, row["item"], json.dumps(binding)))
            if created.rowcount and depth < 8:
                try:
                    _sync(db, child, depth+1)
                except (OSError, ValueError):
                    pass  # The next hook/report will retry the exact child ID.

    advance(home(), session, state, save)
    if ((closing and (state.get("turn") or {}).get("turnId") != closing)
            or (origin and saw_turn and not state.get("turn"))):
        db.execute("DELETE FROM sessions WHERE session=?", (session,))
        return None
    db.execute("UPDATE sessions SET state=? WHERE session=?", (json.dumps(state), session))
    return state


def sync_hook(session, *, finishing=False):
    if not _database().is_file() or not isinstance(session, str) or not SESSION_ID.fullmatch(session):
        return
    with _connect(hook=True) as db:
        _inherit(db, session)
        state = _sync(db, session)
        if usage_service.SERVICE_URL and db.execute(
                "SELECT 1 FROM upload_discovery WHERE endpoint=?", (usage_service.SERVICE_URL,)).fetchone():
            return True
        return bool(db.execute("""SELECT 1 FROM upload_config c WHERE
            EXISTS (SELECT 1 FROM upload_queue) OR (? AND EXISTS (
                SELECT 1 FROM sessions s JOIN items i ON i.key=s.item
                WHERE s.session=? AND i.scope=c.scope))""",
            (bool(finishing and state and state.get("turn")), session)).fetchone())


def _label(value, limit):
    if not isinstance(value, str):
        return None
    text = redact(" ".join(value.split()))
    text = "".join(c for c in text if c.isprintable())
    return text[:limit].strip() or None


def _identity(item, organization, region):
    from . import desktop_auth

    item_id = str(item.get("id") or "")
    number = str(item.get("serialNumber") or "").strip()
    title = _label(item.get("subject"), TITLE_LIMIT)
    if not RESOURCE_ID.fullmatch(item_id) or not RESOURCE_ID.fullmatch(number) or not title:
        raise ValueError("缺少工作项 ID、编号或标题，未开始统计。")
    from .projex_cli import CENTRAL_HOSTS
    if region and urlsplit(region).netloc.lower() not in CENTRAL_HOSTS:
        host = urlsplit(region).hostname
        if not host:
            raise ValueError("无法确认云效实例。")
        scope = "region:" + host
    else:
        embedded = item.get("organization")
        org = (organization or item.get("organizationId")
               or (embedded.get("id") if isinstance(embedded, dict) else None)
               or desktop_auth.setting(desktop_auth.ORG))
        if not org or not RESOURCE_ID.fullmatch(str(org)):
            raise ValueError("无法确认云效组织，请指定组织 ID。")
        scope = "org:" + str(org)
    return (scope, item_id, number, title, str((item.get("space") or {}).get("id") or ""))


def _account(item, scope):
    """Read the signed-in effort owner only on bind, outside the SQLite write lock."""
    from .connection import current_user

    org = scope[4:] if scope.startswith("org:") else None
    embedded = item.get("organization")
    embedded = embedded if isinstance(embedded, dict) else {}
    ids = {str(value) for value in (org, item.get("organizationId"), embedded.get("id")) if value}
    if len(ids) > 1:
        raise ValueError("工作项与所选云效组织不一致，未开始统计。")
    try:
        user = current_user(org)
    except (RuntimeError, ValueError, OSError):
        user = None
    name = _label(item.get("organizationName") or embedded.get("name"), ORG_NAME_LIMIT)
    # Region instances don't support the central organization's listing API.
    if org and not name:
        try:
            result = cli_json(["aliyun", "devops", "base-list-organizations"], "查询云效组织名称", timeout=8)
            rows = record_list(result, "查询云效组织名称")
            matches = [row for row in rows if str(row.get("id") or "") == org]
            if len(matches) == 1:
                name = _label(matches[0].get("name"), ORG_NAME_LIMIT)
        except (RuntimeError, ValueError, OSError):
            pass
    return {"yunxiaoUserId": user if valid_id(user) and redact(user) == user else None,
            "organizationName": name}


def _device(db, scope):
    # A local, per-scope ID survives credential rotation and also works offline.
    row = db.execute("SELECT device FROM usage_devices WHERE scope=?", (scope,)).fetchone()
    if row:
        return row["device"]
    existing = db.execute("SELECT member FROM upload_config WHERE scope=?", (scope,)).fetchone()
    device = (existing["member"] if existing and DEVICE.fullmatch(existing["member"])
              else "device-" + secrets.token_hex(12))
    db.execute("INSERT INTO usage_devices VALUES (?,?)", (scope, device))
    return device


def _session():
    sid = current_session()
    if not SESSION_ID.fullmatch(sid):
        raise ValueError("请在要记录的 Codex 对话中开始或停止统计。")
    return sid


def _item(row, attribution=None):
    return {"id": row["id"], "number": row["number"], "title": row["title"],
            "scope": row["scope"], "projectId": row["project"], **(attribution or {})}


def start(item, organization, region):
    session = _session()
    identity = _identity(item, organization, region)
    account = _account(item, identity[0])
    with _connect() as db:
        _inherit(db, session)
        state = _sync(db, session)
        if state is None:
            # On first bind, use prior cumulative counters as a baseline only.
            # Only an in-flight opening turn can be attributed retroactively.
            state = {"fresh": True}
            advance(home(), session, state, lambda _: None, linked=False)
        state.pop("stopAfterTurn", None)
        if state.get("parentEventId") and not db.execute("""SELECT 1 FROM sessions s JOIN items i ON i.key=s.item
                WHERE s.session=? AND i.scope=? AND i.id=?""", (session, *identity[:2])).fetchone():
            for key in ("parentEventId", "parentSession", "fromMs"):
                state.pop(key, None)
        state["attribution"] = dict(account, deviceId=_device(db, identity[0]),
                                    number=identity[2], title=identity[3])
        db.execute("""INSERT INTO items (scope,id,number,title,project) VALUES (?,?,?,?,?)
                      ON CONFLICT(scope,id) DO UPDATE SET number=excluded.number,
                      title=excluded.title, project=excluded.project""", identity)
        row = db.execute("SELECT * FROM items WHERE scope=? AND id=?", identity[:2]).fetchone()
        db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?,?)",
                   (session, row["key"], json.dumps(state)))
        usage_service.note_start(db, identity[0], state.get("turn"))
        result = {"active": True, "workitem": _item(row, state["attribution"]),
                  "includesCurrentTurn": bool(state.get("turn"))}
        if not account["yunxiaoUserId"]:
            result["warning"] = "未能核实云效账号，用量将单列为未关联。请核对权限后重新关联。"
        return result


def stop(*, after_turn=False):
    """Exclude a standalone control turn or include a final turn that performed work."""
    session = _session()
    if not _database().exists():
        return {"active": False}
    with _connect() as db:
        row = db.execute("SELECT i.*,s.state FROM items i JOIN sessions s ON s.item=i.key WHERE s.session=?",
                         (session,)).fetchone()
        if not row:
            return {"active": False}
        result = {"active": False, "workitem": _item(row, json.loads(row["state"]).get("attribution"))}
        try:
            state = _sync(db, session)
            if after_turn and state and state.get("turn"):
                state["stopAfterTurn"] = state["turn"]["turnId"]
                db.execute("UPDATE sessions SET state=? WHERE session=?", (json.dumps(state), session))
                return dict(result, active=True, stoppingAfterTurn=True)
        except (ValueError, OSError):
            result["warning"] = "会话记录不可读，未能补齐本次用量。已停止关联。"
        db.execute("DELETE FROM sessions WHERE session=?", (session,))
        return result


def _date(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat() if ms is not None else None


def _summary(item, turns, details, organization_name=None):
    turns.sort(key=lambda t: (t["startedAtMs"] or 0, t["turnId"]))
    users, totals = UserTotals(), Breakdown()
    primary = [t for t in turns if not t.get("parentEventId")]
    for turn in turns:
        users.add(item["scope"], turn)
        totals.add(turn)
    if not organization_name:
        organization_name = next((t["organizationName"] for t in reversed(turns) if t.get("organizationName")), None)
    measured = [t["durationMs"] for t in primary if t["durationMs"] is not None]
    result = {
        "workitem": dict(_item(item), organizationName=organization_name), "turnCount": len(primary),
        "byUser": list(users.rows()), **totals.result(),
        "interruptedTurns": sum(t["status"] == "interrupted" for t in primary),
        "durationMs": sum(measured) if measured else None,
        "models": sorted({m for t in turns for m in t["models"]}),
        "missingDurationTurns": len(primary) - len(measured),
        "missingTokenTurns": sum(t["tokens"] is None for t in primary),
        "partialTokenTurns": sum(bool(t["partial"]) for t in primary),
        "missingModelTurns": sum(not t["models"] for t in primary),
    }
    if details:
        for t in turns:
            t.setdefault("agent", "codex")
            t["eventId"] = event_id(item["scope"], t["sessionId"], t["turnId"])
            t["startedAt"] = _date(t.pop("startedAtMs"))
            t["endedAt"] = _date(t.pop("endedAtMs"))
        result["turns"] = turns
    return result


def report(reference=None, *, details=False, scope=None, only_current=False, by_user=False):
    result = {"active": None, "items": [], "unsyncedSessions": 0, "stoppingAfterTurn": False}
    overall = Breakdown()
    result["summary"] = overall.result()
    if by_user:
        users = UserTotals()
        result["users"] = []
    if not _database().is_file():
        return result
    current = current_session()
    with _connect() as db:
        if only_current:
            # Status shows an item total, so catch up its other chats even without hooks.
            bindings = db.execute("""SELECT session,item FROM sessions
                                     WHERE item=(SELECT item FROM sessions WHERE session=?)""",
                                  (current,)).fetchall()
        else:
            bindings = db.execute("SELECT session,item FROM sessions").fetchall()
        active = {}
        for binding in bindings:
            session = binding["session"]
            try:
                state = _sync(db, session)
                if state is None:
                    continue
            except (ValueError, OSError):
                result["unsyncedSessions"] += 1
                state = {}
            active[session] = (binding["item"], state)
        current_key, current_state = active.get(current, (None, {}))
        result["stoppingAfterTurn"] = bool(current_state.get("stopAfterTurn"))
        org_names = {key: s["attribution"]["organizationName"] for key, s in active.values()
                     if s.get("attribution", {}).get("organizationName")}
        for item in db.execute("SELECT * FROM items ORDER BY number,scope,id"):
            key = item["key"]
            if current_key == key:
                result["active"] = _item(item, current_state.get("attribution"))
            if only_current and current_key != key:
                continue
            if scope and item["scope"] != scope:
                continue
            if reference and reference.casefold() not in (item["number"].casefold(), item["id"].casefold()):
                continue
            if by_user:
                for row in db.execute("SELECT data FROM turns WHERE item=?", (key,)):
                    turn = json.loads(row["data"])
                    users.add(item["scope"], turn)
                    overall.add(turn)
                continue
            pending = sum(bool(s.get("turn")) for bound, s in active.values() if bound == key)
            turns = [dict(json.loads(row["data"]), sessionId=row["session"]) for row in db.execute(
                "SELECT session,data FROM turns WHERE item=?", (key,))]
            for turn in turns:
                overall.add(turn)
            result["items"].append(dict(_summary(item, turns, details, org_names.get(key)), pendingTurns=pending))
        result["summary"] = overall.result()
        if by_user:
            result["users"] = list(users.rows())
    return result


def main(argv=None, *, prog=None):
    parser = argparse.ArgumentParser(prog=prog, description="按云效工作项、Agent 和模型统计用量")
    actions = parser.add_subparsers(dest="action", required=True)
    begin = actions.add_parser("start", help="关联当前对话，从正在执行的这一轮开始")
    begin.add_argument("workitem", help="云效工作项编号、ID 或分享链接")
    begin.add_argument("--organization-id")
    begin.add_argument("--project")
    runner = actions.add_parser("run", help="执行已授权的外部 Agent，自动归入当前工作项并转发结构化输出")
    runner.add_argument("agent", choices=("pi", "kimi", "agy"))
    runner.add_argument("args", nargs=argparse.REMAINDER)
    end = actions.add_parser("stop", help="结算已结束的轮次并停止关联")
    end.add_argument("--after-turn", action="store_true", help="将当前开发轮次计入后再停止")
    actions.add_parser("status", help="查看当前对话关联的工作项")
    actions.add_parser("sync-status", help="离线查看团队用量上传配置及待传数量")
    actions.add_parser("sync", help="补传已开启的团队用量，不包含启用前的历史")
    actions.add_parser("disable-sync", help="关闭团队上传，清除本机待传队列和专用凭据，保留本机用量")
    show = actions.add_parser("report", help="查看本机已关联工作项的统计")
    show.add_argument("workitem", nargs="?", help="工作项编号或 ID，省略时按工作项分组")
    view = show.add_mutually_exclusive_group()
    view.add_argument("--details", action="store_true", help="包含每轮明细")
    view.add_argument("--by-user", action="store_true", help="按组织和云效用户 ID 汇总运行时长及 Token")
    view.add_argument("--summary", action="store_true", help="仅显示总量、Agent、模型和交叉明细")
    show.add_argument("--scope", help="仅显示指定范围，如 org:团队ID")
    args = parser.parse_args(argv)
    try:
        if args.action == "run":
            from .usage_agents import run
            return run(args.agent, args.args)
        if args.action == "disable-sync":
            from . import usage_upload
            usage_upload.disable()
            data = usage_upload.status()
        elif args.action in ("sync", "sync-status"):
            from . import usage_upload
            data = usage_upload.upload() if args.action == "sync" else usage_upload.status()
        elif args.action == "start":
            from . import desktop_auth
            from .projex_cli import resolve_reference
            from .workitem_context import WorkitemGraph
            _session()
            region = desktop_auth.setting(desktop_auth.REGION)
            ref, org, project, _ = resolve_reference(args.workitem, args.organization_id, args.project, region)
            data = start(WorkitemGraph(org).resolve_item(ref, project), org, region)
        elif args.action == "stop":
            data = stop(after_turn=args.after_turn)
        elif args.action == "status":
            data = report(only_current=True)
        else:
            data = report(args.workitem, details=args.details, scope=args.scope, by_user=args.by_user)
            if args.summary:
                data = dict(data["summary"], unsyncedSessions=data["unsyncedSessions"])
        if args.action in ("start", "stop"):
            from . import usage_worker
            usage_worker.schedule(data)
    except (ValueError, RuntimeError) as exc:
        print(redact(str(exc)), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error):
        print("无法读取或保存本机用量，请检查会话和统计目录权限。", file=sys.stderr)
        return 1
    print(safe_json(data, redact))
    return 0

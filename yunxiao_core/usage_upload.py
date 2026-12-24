"""Optional team delivery. Local reports never open the vault or contact a server."""

import http.client
import json
import re
import secrets
import time

from . import credential_store, task_usage, usage_service, usage_outbox as outbox
from .usage_wire import (MAX_BATCH, MAX_BYTES, device_id, encode_turn, receiver_url,
                         scope_key, valid_id, valid_scope)


def _now():
    return time.time_ns() // 1_000_000


class RejectedBatch(RuntimeError):
    """This batch was explicitly rejected, not a transport failure."""


def _request(endpoint, token=None, batch=None, *, enroll=False, audit=False):
    url = receiver_url(endpoint)
    if token is not None and not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", token):
        raise RuntimeError("请使用团队用量服务单独签发的令牌。")
    # Direct connections never forward a bearer credential on redirects.
    kind = http.client.HTTPConnection if url.scheme == "http" else http.client.HTTPSConnection
    conn = kind(url.hostname, url.port, timeout=6)
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(batch, separators=(",", ":")).encode() if batch else None
    route = "account" if token is not None else "scopes"
    if batch:
        route = "enroll" if enroll else ("receipts" if audit else "turns")
    path = url.path.rstrip("/") + "/v1/" + route
    try:
        conn.request("POST" if batch else "GET", path, body=body, headers=headers)
        response = conn.getresponse()
        if route == "turns" and response.status in (400, 409, 413, 422):
            raise RejectedBatch(f"团队用量服务拒绝该批记录 HTTP {response.status}。")
        if response.status != 200:
            raise RuntimeError(f"团队用量服务返回 HTTP {response.status}，请检查地址、令牌及权限。")
        data = response.read(16385)
        if len(data) > 16384:
            raise ValueError()
        return json.loads(data)
    except (ValueError, RecursionError, OSError, http.client.HTTPException):
        raise RuntimeError("连接团队用量服务失败或响应无效，请核对网络和地址。") from None
    finally:
        conn.close()


def verify(endpoint, token):
    record = _request(endpoint, token)
    if (not isinstance(record, dict) or set(record) != {"scope", "member"}
            or not valid_scope(record["scope"]) or not valid_id(record["member"])
            or token in record["scope"] or token in record["member"]):
        raise RuntimeError("团队用量服务未返回有效的组织范围和成员代号。")
    return dict(record, endpoint=endpoint)


def _save(db, account, token, since=None):
    link = secrets.token_hex(16)
    saved = dict(account, link=link, home=str(task_usage.home()), token=token)
    credential_store.credential("write", json.dumps(saved).encode(), service="usage")
    current = db.execute("SELECT endpoint,scope,member FROM upload_config").fetchone()
    if current and dict(current) == account:
        # The row boundary freezes queued retries, the time boundary covers late imports.
        db.execute("""UPDATE upload_config SET link=?,last_error=NULL,retry_ms=0,
                      context_since_ms=CASE WHEN context_floor IS NULL THEN ? ELSE context_since_ms END,
                      context_floor=COALESCE(context_floor,(SELECT COALESCE(MAX(rowid),0) FROM turns))""",
                   (link, _now()))
        return
    # Never forward an earlier destination's backlog to a different account.
    outbox.reset(db)
    db.execute("""INSERT OR REPLACE INTO upload_config(singleton,link,endpoint,scope,member,since_ms,context_floor)
                  VALUES (1,?,?,?,?,?,0)""",
               (link, account["endpoint"], account["scope"], account["member"], _now() if since is None else since))


def enable(account, token):
    with task_usage._connect() as db:
        _save(db, account, token)
        db.execute("DELETE FROM upload_preference")


def _discover(automatic):
    """Use the packaged service only. The initial GET sends no scope, device or usage data."""
    endpoint = usage_service.SERVICE_URL
    if not endpoint:
        return
    with task_usage._connect() as db:
        if db.execute("SELECT 1 FROM upload_config").fetchone():
            return
        # Preserve completed turns before trying a potentially offline server.
        for row in db.execute("""SELECT session FROM sessions JOIN items ON item=items.key
            JOIN upload_discovery d ON d.scope=items.scope WHERE d.endpoint=?""", (endpoint,)).fetchall():
            try:
                task_usage._sync(db, row["session"])
            except (OSError, ValueError):
                pass
        candidates = db.execute("""SELECT scope,since_ms,record_floor FROM upload_discovery
            WHERE endpoint=? AND retry_ms<=? ORDER BY since_ms""",
            (endpoint, _now() if automatic else 2**62)).fetchall()
    if not candidates:
        return
    try:
        response = _request(endpoint)
        allowed = response.get("scopes") if isinstance(response, dict) else None
        if (not isinstance(allowed, list) or
                not all(isinstance(k, str) and re.fullmatch("[a-f0-9]{64}", k) for k in allowed)):
            raise RuntimeError("服务端未返回有效的组织范围。")
        with task_usage._connect() as db:
            if (db.execute("SELECT 1 FROM upload_config").fetchone()
                    or db.execute("SELECT 1 FROM upload_preference WHERE choice='disabled'").fetchone()):
                return
            for scope, since, record_floor in candidates:
                if scope_key(scope) not in allowed:
                    db.execute("DELETE FROM upload_discovery WHERE endpoint=? AND scope=?", (endpoint, scope))
                    continue
                token = secrets.token_urlsafe(32)
                _save(db, dict(endpoint=endpoint, scope=scope, member=device_id(token)), token, since)
                db.execute("UPDATE upload_progress SET record_floor=?", (record_floor,))
                db.execute("INSERT OR REPLACE INTO upload_preference VALUES (1,'pending')")
                outbox.recover(db, db.execute("SELECT * FROM upload_config").fetchone())
                break
    except RuntimeError as error:
        with task_usage._connect() as db:
            db.execute("UPDATE upload_discovery SET retry_ms=?, last_error=? WHERE endpoint=?",
                       (_now()+60000, str(error), endpoint))
        raise


def disable():
    with task_usage._connect() as db:
        saved = db.execute("DELETE FROM upload_config").rowcount
        outbox.reset(db)
        db.execute("INSERT OR REPLACE INTO upload_preference VALUES (1,'disabled')")
    from . import usage_schedule
    usage_schedule.remove()
    if saved:
        credential_store.credential("delete", service="usage")


def status():
    from . import usage_schedule
    if task_usage._database().is_file():
        with task_usage._connect() as db:
            row = db.execute("""SELECT endpoint,scope,member,since_ms AS enabledAtMs,
                context_floor IS NOT NULL AS sharesAttribution,
                (SELECT choice FROM upload_preference) AS registration,
                last_sync_ms AS lastSyncMs,last_error AS lastError,
                retry_ms AS nextRetryMs, unsynced AS unsyncedSessions,last_audit_ms AS lastAuditMs,
                (SELECT COUNT(*) FROM upload_receipts) AS confirmed,
                (SELECT COUNT(*) FROM upload_problems) AS deferred,
                (SELECT COUNT(*) FROM upload_queue) AS pending FROM upload_config,upload_progress""").fetchone()
            if row:
                return dict(row, enabled=True, sharesAttribution=bool(row["sharesAttribution"]),
                            periodicRetry=usage_schedule.installed())
            pending = db.execute("""SELECT endpoint,retry_ms AS nextRetryMs,last_error AS lastError
                                    FROM upload_discovery WHERE endpoint=? LIMIT 1""",
                                 (usage_service.SERVICE_URL,)).fetchone()
            if pending:
                return dict(pending, enabled=False, registration="checking", pending=0,
                            periodicRetry=usage_schedule.installed())
    return {"enabled": False, "pending": 0}


def _token(config):
    try:
        account = json.loads(credential_store.credential("read", service="usage"))
        if (isinstance(account, dict) and account.get("home") == str(task_usage.home())
                and all(account.get(k) == config[k] for k in ("link", "scope", "member", "endpoint"))
                and isinstance(account.get("token"), str)):
            return account["token"]
    except (ValueError, RuntimeError):
        pass
    raise RuntimeError("团队用量账号不可用，请解锁凭据库或重新配置。")


def _deliver(config, rows, token):
    payload = {"scope": config["scope"], "member": config["member"], "events": []}
    size = len(json.dumps(payload).encode())
    for row in rows:
        event = encode_turn(row)
        size += len(json.dumps(event).encode()) + 2
        if size > MAX_BYTES:
            break
        payload["events"].append(event)
    if not payload["events"]:
        raise ValueError("单轮数据过大。")
    receipt = _request(config["endpoint"], token, payload)
    if receipt != {"accepted": [event["eventId"] for event in payload["events"]]}:
        raise RuntimeError("服务端未确认全部轮次，已保留待传记录。")
    return rows[:len(payload["events"])]


def _send(config, rows, token):
    """Bisect only rejected batches. A timeout keeps the whole unconfirmed batch intact."""
    try:
        confirmed = _deliver(config, rows, token)
    except (RejectedBatch, ValueError, KeyError, TypeError):
        if len(rows) == 1:
            outbox.defer_one(config["link"], rows[0], _now())
            return 0
        middle = len(rows)//2
        return _send(config, rows[:middle], token) + _send(config, rows[middle:], token)
    return outbox.acknowledge(config["link"], confirmed, _now())


def _register(config, token):
    identity = _request(config["endpoint"], token, {"scope": config["scope"]}, enroll=True)
    if identity != {"scope": config["scope"], "member": config["member"]}:
        raise RuntimeError("设备登记回执不匹配，未发送用量。")
    with task_usage._connect() as db:
        if not db.execute("SELECT 1 FROM upload_config WHERE link=?", (config["link"],)).fetchone():
            raise RuntimeError("上传设置已经变更。")
        db.execute("UPDATE upload_preference SET choice='registered' WHERE choice='pending'")


def upload(*, automatic=False, reconcile=False, scheduled=False):
    if not task_usage._database().exists():
        return {"enabled": False, "sent": 0, "pending": 0}
    _discover(automatic)
    with task_usage._connect(hook=automatic) as db:
        config = db.execute("""SELECT *,(SELECT choice FROM upload_preference) AS registration
                               FROM upload_config""").fetchone()
        if not config:
            return {"enabled": False, "sent": 0, "pending": 0}
        if config["registration"] and config["endpoint"] != usage_service.SERVICE_URL:
            reason = "统一服务地址已变化，暂停发送并保留原有待传记录。"
            db.execute("UPDATE upload_config SET last_error=?", (reason,))
            return {"enabled": False, "sent": 0, "lastError": reason,
                    "pending": db.execute("SELECT COUNT(*) FROM upload_queue").fetchone()[0]}
        if not automatic or reconcile:
            outbox.recover(db, config)
        if automatic and config["retry_ms"] > _now():
            return
        link = config["link"]
        audit = outbox.due_receipts(db, link, _now()) if (reconcile or not automatic) else []
    sent = 0
    token = None
    try:
        # A scheduled run drains multiple batches. A short-lived hook handles just one.
        for _ in range(100 if not automatic or scheduled else 1):
            with task_usage._connect(hook=automatic) as db:
                rows = outbox.batch(db, link, _now())
            if not rows:
                break
            if token is None:
                token = _token(config)
                if config["registration"] == "pending":
                    _register(config, token)
            sent += _send(config, rows, token)
        if audit:
            token = token or _token(config)
            response = _request(config["endpoint"], token, {"eventIds": audit}, audit=True)
            known = response.get("known") if isinstance(response, dict) else None
            outbox.reconcile_receipts(link, audit, known, _now())
            with task_usage._connect() as db:
                rows = outbox.batch(db, link, _now())
            if rows:
                sent += _send(config, rows, token)
    except RuntimeError as error:
        outbox.failure(link, str(error), _now())
        raise
    if not automatic:
        return dict(status(), sent=sent)

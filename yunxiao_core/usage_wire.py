"""A narrow, versioned contract for the optional team usage receiver."""

import hashlib
import json
import re
from urllib.parse import urlsplit

from .identifiers import RESOURCE_ID
from .usage_totals import COUNTERS, add_counts


MAX_BATCH = 50
MAX_BYTES = 256 * 1024
MODEL = re.compile(r"[\w./:+@-]{1,160}")
SCOPE = re.compile(r"(?:org:[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}|region:[a-zA-Z0-9.:-]{1,253})")
DEVICE = re.compile(r"device-[0-9a-f]{24}")
TITLE_LIMIT = 1024
ORG_NAME_LIMIT = 256
ATTRIBUTION = {"yunxiaoUserId", "organizationName", "title", "deviceId"}


def valid_id(value):
    return isinstance(value, str) and len(value) <= 128 and RESOURCE_ID.fullmatch(value)


def valid_scope(value):
    return isinstance(value, str) and SCOPE.fullmatch(value)


def scope_key(scope):
    return hashlib.sha256(("DevAssist-scope:" + scope).encode()).hexdigest()


def receiver_url(endpoint):
    try:
        url = urlsplit(endpoint if isinstance(endpoint, str) else "")
        port = url.port
    except ValueError:
        raise RuntimeError("请核对接收服务地址。") from None
    local = url.scheme == "http" and url.hostname in ("127.0.0.1", "::1")
    if (not url.hostname or not endpoint.isascii() or not endpoint.isprintable()
            or (url.scheme != "https" and not local) or port == 0
            or "@" in url.netloc or "\\" in endpoint or " " in endpoint or "?" in endpoint or "#" in endpoint
            or not re.fullmatch(r"[/a-zA-Z0-9_.-]*", url.path)
            or any(part in (".", "..") for part in url.path.split("/"))):
        raise RuntimeError("请使用团队 HTTPS 根地址，本机测试可用 http://127.0.0.1 加端口。")
    return url


def device_id(token):
    # Random installation identity. No username, serial number or business credential.
    return "device-" + hashlib.sha256(("DevAssist-device:" + token).encode()).hexdigest()[:24]


def _metric(value):
    return value is None or (type(value) is int and 0 <= value < 2**53)


def _label(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and value == value.strip()


def event_id(scope, session, turn):
    return hashlib.sha256(json.dumps([scope, session, turn]).encode()).hexdigest()


def _counts(counts):
    return (isinstance(counts, dict) and set(counts) == set(COUNTERS.values())
            and counts["totalTokens"] is not None and all(_metric(n) for n in counts.values()))


def validate(event):
    fields = {"eventId", "workitemId", "number", "startedAtMs", "durationMs", "status",
              "models", "tokens", "partial"}
    # The original schema is still valid for older clients and unchanged retries.
    if not isinstance(event, dict):
        raise ValueError("用量字段不匹配。")
    if "agent" in event:
        fields.add("agent")
        if event["agent"] != "codex":
            fields.add("parentEventId")
            parent = event.get("parentEventId")
            if (event["agent"] not in ("codex-subagent", "agy", "pi", "kimi")
                    or not isinstance(parent, str) or not re.fullmatch("[0-9a-f]{64}", parent)
                    or parent == event.get("eventId")):
                raise ValueError("Agent 来源无效。")
    if "modelUsage" in event:
        fields.add("modelUsage")
    if set(event) not in (fields, fields | ATTRIBUTION):
        raise ValueError("用量字段不匹配。")
    if "yunxiaoUserId" in event:
        user, org, device = event["yunxiaoUserId"], event["organizationName"], event["deviceId"]
        if ((user is not None and not valid_id(user))
                or (org is not None and not _label(org, ORG_NAME_LIMIT))
                or not _label(event["title"], TITLE_LIMIT)
                or not isinstance(device, str) or not DEVICE.fullmatch(device)):
            raise ValueError("用量归属信息无效。")
    counts = event["tokens"]
    models = event["models"]
    if (not isinstance(event["eventId"], str) or not re.fullmatch("[0-9a-f]{64}", event["eventId"])
            or not valid_id(event["workitemId"]) or not valid_id(event["number"])
            or type(event["startedAtMs"]) is not int or not 0 <= event["startedAtMs"] < 253402300800000
            or not _metric(event["durationMs"])
            or event["status"] not in ("completed", "interrupted", "incomplete")
            or type(event["partial"]) is not bool
            or not isinstance(models, list) or len(models) > 16
            or not all(isinstance(m, str) and MODEL.fullmatch(m) for m in models)
            or (counts is not None and not _counts(counts))):
        raise ValueError("用量数据无效。")
    if "modelUsage" in event:
        parts = event["modelUsage"]
        if not isinstance(parts, list) or not 1 <= len(parts) <= 17:
            raise ValueError("模型明细无效。")
        seen, combined = set(), {}
        for part in parts:
            if (not isinstance(part, dict) or set(part) != {"model", "tokens"}
                    or (part["model"] is not None and part["model"] not in models)
                    or part["model"] in seen or not _counts(part["tokens"])):
                raise ValueError("模型明细无效。")
            seen.add(part["model"])
            add_counts(combined, part["tokens"])
        if combined != counts:
            raise ValueError("模型明细与计量合计不一致。")
    return event


def encode_turn(row):
    # Always send the original binding, never the account or title at retry time.
    turn = json.loads(row["data"])
    counts = turn["tokens"]
    event = {
        "eventId": event_id(row["scope"], row["session"], row["turn"]),
        "workitemId": row["id"], "number": turn.get("number", row["number"]),
        "startedAtMs": turn["startedAtMs"], "durationMs": turn["durationMs"],
        "status": turn["status"], "models": turn["models"], "partial": turn["partial"],
        "tokens": {k: counts.get(k) for k in COUNTERS.values()} if counts is not None else None,
    }
    for field in ("agent", "parentEventId", "modelUsage"):
        if field in turn:
            event[field] = turn[field]
    if ("yunxiaoUserId" in turn and row["share_context"]
            and turn["startedAtMs"] >= row["context_since_ms"]):
        event.update({field: turn[field] for field in ATTRIBUTION})
    return validate(event)

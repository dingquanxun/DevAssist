"""Read only turn metadata from a bound Codex desktop rollout, incrementally."""

from datetime import datetime
import json
import re

from .usage_totals import COUNTERS, add_counts


SESSION_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
# Ordinary prompts, tool results, images and assistant responses are skipped.
METADATA = re.compile(br'^\s*\{[^{}]{0,200}"type"\s*:\s*"(?:turn_context|event_msg)"')
EVENT = re.compile(br'"type"\s*:\s*"(?:turn_context|task_started|token_count|model_reroute|task_complete|turn_aborted)"')
CHILD = re.compile(br'"type"\s*:\s*"(?:SubAgentActivity|collab_agent_spawn_end|CommandExecution|exec_command_end)"')


def find_log(home, session, previous=None):
    """Only follow the exact session name, including after a chat was archived."""
    if not SESSION_ID.fullmatch(session):
        raise ValueError("当前对话 ID 无效。")
    roots = (home / "sessions", home / "archived_sessions")
    pattern = f"rollout-*-{session}.jsonl"

    def allowed(path):
        return (path.match(pattern) and path.is_file() and not path.is_symlink()
                and any(path.resolve().is_relative_to(root) for root in roots))

    if previous:
        path = home / previous
        if allowed(path):
            return path
    paths = [p for root in roots if root.is_dir() for p in root.rglob(pattern) if allowed(p)]
    if len(paths) != 1:
        raise ValueError("找不到唯一的本轮 Codex 会话记录，无法确认用量。")
    return paths[0]


def _time(value, timestamp):
    if type(value) in (int, float) and 0 <= value < 253402300800:
        return int(value * 1000)
    if isinstance(timestamp, str):
        try:
            dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return int(dt.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            pass
    return None


def _int(value):
    return value if type(value) is int and value >= 0 else None


def _counts(raw):
    if not isinstance(raw, dict):
        return None
    counts = {dst: _int(raw.get(src)) for src, dst in COUNTERS.items()}
    if counts["totalTokens"] is None:
        if counts["inputTokens"] is None or counts["outputTokens"] is None:
            return None
        counts["totalTokens"] = counts["inputTokens"] + counts["outputTokens"]
    return counts


def _add_usage(state, info):
    if not isinstance(info, dict):
        return
    previous = state.get("base")
    total = _counts(info.get("total_token_usage"))
    last = _counts(info.get("last_token_usage"))
    turn = state.get("turn")
    if total is not None:
        state["base"] = total
    if turn is None:
        return
    if not total:
        if last:
            # Never subtract the same attempt again from the next cumulative update.
            state["base"] = None
            turn["partial"] = True
        else:
            return
    elif total == previous:
        # Rate-limit notifications can repeat the same usage snapshot.
        return
    elif previous and total["totalTokens"] >= previous["totalTokens"]:
        last = {key: value - previous[key]
                if value is not None and previous[key] is not None and value >= previous[key] else None
                for key, value in total.items()}
    elif previous:
        # A reset may follow compaction. A smaller counter is not a negative charge.
        turn["partial"] = True
        if not last:
            return
    elif not last:
        if not state.get("fresh"):
            turn["partial"] = True
            return
        last = total
    elif last["totalTokens"] != total["totalTokens"]:
        turn["partial"] = True
    before = turn.get("tokens")
    # A turn can be rerouted. Charge each counter delta to the model active at that instant.
    if before and "_parts" not in turn:
        turn["_parts"] = {"": dict(before)}  # Upgraded during a running turn.
    parts = turn.setdefault("_parts", {})
    model = turn.get("_model", "")
    add_counts(parts.setdefault(model, {}), last)
    turn["tokens"] = last if not before else {
        k: before[k] + v if before[k] is not None and v is not None else None
        for k, v in last.items()
    }


def _finish(turn, payload, timestamp, status):
    end = _time(payload.get("completed_at"), timestamp)
    start = turn["startedAtMs"]
    duration = _int(payload.get("duration_ms"))
    if duration is None and start is not None and end is not None and end >= start:
        duration = end - start
    turn.pop("_model", None)
    parts = turn.pop("_parts", {})
    if parts and (len(turn["models"]) != 1 or set(parts) != set(turn["models"])):
        for counters in parts.values():
            for key, overall in turn["tokens"].items():
                if overall is None:
                    counters[key] = None
        turn["modelUsage"] = [{"model": m or None, "tokens": v} for m, v in parts.items()]
    turn.update(status=status, endedAtMs=end, durationMs=duration)
    return turn


def _event(state, row, emit):
    payload = row.get("payload")
    if not isinstance(payload, dict):
        return
    kind = "turn_context" if row.get("type") == "turn_context" else payload.get("type")
    turn_id = payload.get("turn_id")
    turn = state.get("turn")
    timestamp = row.get("timestamp")
    if kind == "task_started" and isinstance(turn_id, str) and SESSION_ID.fullmatch(turn_id):
        if turn and turn["turnId"] == turn_id:
            return
        if turn:
            emit(_finish(turn, {}, None, "incomplete"))
        state["turn"] = {"turnId": turn_id, "startedAtMs": _time(payload.get("started_at"), timestamp),
                         "models": [], "tokens": None, "partial": False}
    elif turn_id is not None and (turn is None or turn["turnId"] != turn_id):
        return
    elif kind == "token_count":
        _add_usage(state, payload.get("info"))
    elif turn and kind in ("turn_context", "model_reroute"):
        model = payload.get("model") if kind == "turn_context" else payload.get("to_model")
        turn["_model"] = ""
        if isinstance(model, str) and re.fullmatch(r"[\w./:+@-]{1,160}", model):
            turn["_model"] = model
            if model not in turn["models"]:
                turn["models"].append(model)
    elif turn and kind in ("task_complete", "turn_aborted"):
        emit(_finish(turn, payload, timestamp, "completed" if kind == "task_complete" else "interrupted"))
        state["turn"] = None
        state["fresh"] = False


def advance(home, session, state, emit, *, linked=True):
    """Advance an offset and counters together. The caller commits them with the finished rows."""
    path = find_log(home, session, state.get("file"))
    state["file"] = str(path.relative_to(home))
    offset = state.get("offset", 0)
    if offset > path.stat().st_size:
        raise ValueError("会话记录已截断，暂停统计以免重复计算。")
    with path.open("rb") as stream:
        stream.seek(offset)
        for raw in stream:
            if not raw.endswith(b"\n"):
                break  # Not yet flushed by the desktop app. Retry this line next time.
            offset += len(raw)
            if not METADATA.match(raw[:256]):
                continue
            child = linked and state.get("turn") and CHILD.search(raw[:600])
            if not child and not EVENT.search(raw[:600]):
                continue
            try:
                event = json.loads(raw)
            except (ValueError, RecursionError):
                if state.get("turn"):
                    state["turn"]["partial"] = True
                continue
            if child and isinstance(event, dict):
                from .usage_agents import observe
                observe(session, state["turn"], event)
            elif isinstance(event, dict):
                _event(state, event, emit)
    state["offset"] = offset

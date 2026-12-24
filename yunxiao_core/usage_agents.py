"""Read allowlisted CLI usage metadata. Never persist command lines, outputs or external paths."""

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex

from .usage_events import SESSION_ID
from .usage_totals import COUNTERS
from .usage_wire import MODEL

TOOLS = ("pi", "kimi", "agy")
FORMATS = {"pi": ("--mode", "json"), "kimi": ("--output-format", "stream-json"),
           "agy": ("--output-format", "json")}


def digest(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _id(value):
    return value if isinstance(value, str) and SESSION_ID.fullmatch(value) else None


def _model(value):
    return value if isinstance(value, str) and MODEL.fullmatch(value) else None


def _number(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def _option(args, *names):
    for i, arg in enumerate(args):
        key, sep, val = arg.partition("=")
        if key in names:
            return val if sep else (args[i+1] if i+1 < len(args) else None)
    return None


def _counts(agent, raw):
    if not isinstance(raw, dict):
        return None
    if agent == "pi":
        keys = ("input", "output", "cacheRead", "cacheWrite", "reasoning", "totalTokens")
    elif agent == "kimi" and "inputOther" in raw:
        keys = ("inputOther", "output", "inputCacheRead", "inputCacheCreation", "reasoning", "totalTokens")
    else:
        keys = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                "thinking_tokens", "total_tokens")
    if any(k in raw and raw[k] is not None and _number(raw[k]) is None for k in keys):
        return None
    inp, out, read, write, reasoning, total = (_number(raw.get(k)) for k in keys)
    # These native counters report uncached input separately. Normalize to Codex's inclusive input.
    if inp is not None and (keys[0] != "input_tokens" or agent == "agy"):
        inclusive = inp + (read or 0) + (write or 0)
        if total is None or inclusive + (out or 0) <= total:
            inp = inclusive
    if total is None and inp is not None and out is not None:
        total = inp + out
    if _number(total) is None or (inp is not None and _number(inp) is None):
        return None
    return dict(zip(COUNTERS.values(), (inp, read, write, out, reasoning, total)))


def _json(line):
    try:
        value = json.loads(line)
        return value if isinstance(value, dict) else {}
    except (ValueError, RecursionError):
        return {}


def _source(agent, session):
    """Resolve an exact CLI-returned session ID within the tool's local store only."""
    if not _id(session):
        return None
    if agent == "kimi":
        root = Path(os.environ.get("KIMI_CODE_HOME") or Path.home()/".kimi-code")/"sessions"
        pattern = f"*/{session}/agents/main/wire.jsonl"
    elif agent == "pi":
        root = Path(os.environ.get("PI_CODING_AGENT_SESSION_DIR") or
                    Path(os.environ.get("PI_CODING_AGENT_DIR") or Path.home()/".pi/agent")/"sessions")
        pattern = f"**/*{session}.jsonl"
    else:
        root = Path.home()/".gemini/antigravity-cli/brain"
        pattern = f"{session}/.system_generated/logs/transcript_full.jsonl"
    files = [p for p in root.glob(pattern) if not p.is_symlink() and p.is_file()
             and p.resolve().is_relative_to(root.resolve())]
    return files[0] if len(files) == 1 else None


def _stamp(value):
    if isinstance(value, str):
        try:
            value = re.sub(r"(\.\d{6})\d+", r"\1", value)
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                return int(dt.timestamp()*1000)
        except (ValueError, OSError, OverflowError):
            pass
    return _number(value)


class Invocation:
    """One CLI invocation. Prefer a single authoritative source per tool, even on replay."""

    def __init__(self, agent, args, call, started):
        self.agent, self.call, self.started = agent, call, started
        self.model = _model(_option(args, "--model", "-m"))
        self.session = _id(_option(args, "--session-id", "--session", "-S", "--conversation", "--resume", "-r"))
        self.resumed = any(arg.split("=", 1)[0] in ("-c", "--continue", "-r", "--resume",
                           "--conversation", "-S", "--session", "--session-id") for arg in args)
        self.entries = {}
        self.final = None
        self.steps = []
        self.index = 0

    def add(self, key, model, usage, started=None, duration=None, interrupted=False):
        counts = _counts(self.agent, usage)
        if counts is None:
            return
        key = digest(self.agent, key)
        model = _model(model) or self.model
        start = started if started is not None else self.started
        duration = _number(duration)
        self.entries.setdefault(key, {
            "turnId": key, "agent": self.agent, "startedAtMs": start,
            "endedAtMs": start + duration if start is not None and duration is not None else None,
            "durationMs": duration, "models": [model] if model else [], "tokens": counts,
            "partial": False, "status": "interrupted" if interrupted else "completed",
        })

    def _pi(self, msg, session=None, entry=None):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return
        self.index += 1
        key = msg.get("responseId") or msg.get("id")
        if not isinstance(key, str) or not key:
            timestamp = _number(msg.get("timestamp"))
            key = [session or self.session or self.call, timestamp or entry or self.index]
        self.add(key, msg.get("model"), msg.get("usage"), duration=msg.get("durationMs"),
                 interrupted=msg.get("stopReason") in ("error", "aborted"))

    def _kimi(self, row, index, stamp):
        # Some Kimi versions have no request ID. A replayed log record keeps its
        # original timestamp even if the client rewrites the file in another order.
        part = _id(row.get("requestId")) or _id(row.get("messageId"))
        if part:
            key = [self.session, part] if self.session else part
        else:
            key = [self.session or self.call, stamp if stamp is not None else index, _model(row.get("model"))]
        self.add(key, row.get("model"), row.get("usage"), stamp)

    def feed(self, line):
        row = _json(line)
        kind = row.get("type")
        if self.agent == "pi":
            if kind == "message_end":
                self._pi(row.get("message"))
            elif kind == "turn_end":
                self.steps.append(row.get("message"))
            elif kind == "session":
                self.session = _id(row.get("id")) or self.session
            elif kind == "agent_end" and isinstance(row.get("messages"), list):
                # Some versions emit only a final list. Never also count its individual messages.
                self.final = row["messages"]
        elif self.agent == "kimi":
            if kind in ("session.resume_hint", "session.start", "session.started", "result"):
                self.session = _id(row.get("session_id")) or self.session
            if kind == "usage.record" and row.get("usageScope") in (None, "turn"):
                self.steps.append(row)
            if kind == "result" and isinstance(row.get("usage"), dict):
                self.final = row
        elif isinstance(row.get("usage"), dict) and (kind == "result" or "conversation_id" in row):
            self.session = _id(row.get("conversation_id") or row.get("session_id")) or self.session
            self.final = row

    def _file(self, path, ended):
        with path.open("rb") as stream:
            for i, raw in enumerate(stream):
                if self.agent == "kimi":
                    # step.end and usage.record mirror one another. Only the latter carries the model.
                    if b'"usage.record"' not in raw[:160]:
                        continue
                    row = _json(raw)
                    if row.get("type") != "usage.record" or row.get("usageScope") not in (None, "turn"):
                        continue
                    stamp = _stamp(row.get("time"))
                elif self.agent == "pi":
                    if i == 0:
                        if _json(raw).get("id") != self.session:
                            return
                        continue
                    if b'"assistant"' not in raw[:450]:
                        continue
                    row = _json(raw)
                    msg = row.get("message")
                    if row.get("type") != "message" or not isinstance(msg, dict):
                        continue
                    stamp = _stamp(msg.get("timestamp")) or _stamp(row.get("timestamp"))
                else:
                    if b'"PLANNER_RESPONSE"' not in raw[:200]:
                        continue
                    row = _json(raw)
                    if row.get("type") != "PLANNER_RESPONSE":
                        continue
                    stamp = _stamp(row.get("created_at"))
                    model, usage = row.get("model"), row
                    part = row.get("step_index", i)
                # An explicit session can contain many earlier, unrelated task invocations.
                if stamp is None or self.started is None or not self.started <= stamp <= ended:
                    continue
                if self.agent == "pi":
                    self._pi(msg, self.session, row.get("id") or i)
                elif self.agent == "kimi":
                    self._kimi(row, i, stamp)
                else:
                    self.add([self.session, part], model, usage, stamp)

    def finish(self, ended, failed=False):
        if self.agent == "pi" and not self.entries:
            for msg in self.steps or (self.final if not self.resumed else None) or ():
                self._pi(msg)
        # Use the CLI's authoritative final usage for Antigravity, never both its
        # summary and the underlying transcript. Kimi's wire file is per request.
        if not self.entries and self.session:
            try:
                path = _source(self.agent, self.session)
                if path and ended is not None:
                    self._file(path, ended)
            except (OSError, ValueError, RuntimeError):
                pass
        if self.agent == "agy" and self.final and self.entries and not self.resumed:
            models = {m for record in self.entries.values() for m in record["models"]}
            if len(models) == 1:
                self.model = next(iter(models))
            final_counts = _counts(self.agent, self.final["usage"])
            # Prefer a reconciled multi-model split. Preserve valid steps even
            # if the final JSON arrived without a usable counter.
            step_total = sum(e["tokens"]["totalTokens"] for e in self.entries.values())
            if final_counts and (len(models) <= 1 or step_total != final_counts["totalTokens"]):
                if len(models) > 1:
                    self.model = None
                    self.final.pop("model", None)
                self.entries.clear()
        if self.agent == "kimi" and not self.entries:
            for i, row in enumerate(self.steps):
                stamp = _stamp(row.get("time"))
                if stamp is not None and self.started is not None and ended is not None and not self.started <= stamp <= ended:
                    continue
                self._kimi(row, i, stamp)
        if not self.entries and isinstance(self.final, dict):
            row = self.final
            key = row.get("request_id") or row.get("turn_id")
            if isinstance(key, str) and key:
                self.add(key, row.get("model"), row["usage"], interrupted=failed)
            elif not self.resumed:
                # A resumed conversation's rollup can include previous tasks.
                self.add(self.session or self.call, row.get("model"), row["usage"], interrupted=failed)
        if self.entries:
            return list(self.entries.values())
        return [{"turnId": digest(self.agent, self.call, "missing"), "agent": self.agent,
                 "startedAtMs": self.started, "endedAtMs": ended, "durationMs": None,
                 "models": [self.model] if self.model else [], "tokens": None,
                 "status": "interrupted" if failed else "incomplete", "partial": True}]


def _command(command):
    if isinstance(command, list) and command and all(isinstance(arg, str) for arg in command):
        if len(command) >= 3 and command[-2] in ("-lc", "-c"):
            command = command[-1]
        else:
            return command
    if not isinstance(command, str):
        return []
    if not re.search(r"(?:^|[\s/])(agy|pi|kimi)\s", command[:768]):
        return []
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        args = list(lexer)
    except ValueError:
        return []
    if args[:1] == ["cd"] and len(args) > 3 and args[2] == "&&":
        args = args[3:]
    # No path inference from arbitrary scripts, pipes or multiple commands.
    if any(arg in ("|", "||", "&&", ";", "&", ">", ">>", "<", "(", ")") for arg in args):
        return []
    return args


def observe(session, turn, event):
    """Only consume Codex's command/child metadata, never arbitrary function results."""
    payload = event.get("payload")
    if not isinstance(payload, dict) or payload.get("turn_id") not in (None, turn["turnId"]):
        return
    if payload.get("thread_id") not in (None, session):
        return
    item = payload.get("item") if payload.get("type") == "item_completed" else payload
    if not isinstance(item, dict):
        return
    kind = item.get("type")
    if kind in ("SubAgentActivity", "collab_agent_spawn_end"):
        child = _id(item.get("agent_thread_id") or item.get("new_thread_id"))
        if child and child != session:
            turn.setdefault("_children", {})[child] = True
        return
    if kind not in ("CommandExecution", "exec_command_end"):
        return
    args = _command(item.get("command"))
    agent = Path(args[0]).name if args else ""
    call = item.get("id") or item.get("call_id")
    if agent not in TOOLS or not isinstance(call, str) or not call or not any(
            arg in ("-p", "--prompt", "--print") for arg in args[1:]):
        return
    start = _number(payload.get("started_at_ms")) or turn["startedAtMs"]
    end = _number(payload.get("completed_at_ms")) or _stamp(event.get("timestamp"))
    invocation = Invocation(agent, args[1:], digest(session, call), start)
    mode, expected = FORMATS[agent]
    output = item.get("aggregated_output") or item.get("stdout")
    selected = _option(args, mode)
    if isinstance(output, str) and (selected == expected or (agent == "agy" and selected == "stream-json")):
        if agent == "agy" and selected == "json":
            invocation.feed(output)
        if not invocation.final:
            for line in output.splitlines():
                if line.startswith("{"):
                    invocation.feed(line)
    truncated = isinstance(output, str) and re.search(
        r"\d+ (?:tokens|characters) truncated|output truncated", output, re.I)
    for record in invocation.finish(end, bool(item.get("exit_code"))):
        if truncated:
            record["partial"] = True
        turn.setdefault("_agents", {}).setdefault(record["turnId"], record)


def run(agent, args):
    """Run an authorized noninteractive CLI. Capture usage before Codex truncates output."""
    import secrets
    import subprocess
    import sys
    import time

    from . import task_usage as usage
    from .usage_wire import event_id

    def now():
        return time.time_ns() // 1_000_000

    if agent not in TOOLS or not any(arg in ("-p", "--print", "--prompt") for arg in args):
        raise ValueError("请指定 pi、kimi 或 agy 和该工具的非交互参数 -p。")
    option, fmt = FORMATS[agent]
    selected = _option(args, option)
    if selected is not None and selected != fmt and not (agent == "agy" and selected == "stream-json"):
        raise ValueError(f"此工具的用量采集需要 {option} {fmt}。")
    session = usage._session()
    if not usage._database().is_file():
        raise ValueError("请先在当前对话关联工作项。")
    with usage._connect() as db:
        usage._inherit(db, session)
        state = usage._sync(db, session)
        if not state or not state.get("turn"):
            raise ValueError("当前对话没有正在统计的工作轮次。")
        row = db.execute("""SELECT item,scope FROM sessions JOIN items ON item=items.key
                            WHERE session=?""", (session,)).fetchone()
        parent = event_id(row["scope"], session, state["turn"]["turnId"])
        attribution = state.get("attribution", {})

    # No shell, no repository/chdir changes, no lock held during execution.
    invocation = Invocation(agent, args, secrets.token_hex(16), now())
    command = [agent, *([] if selected else [option, fmt]), *args]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE)
    except OSError:
        raise RuntimeError(f"无法启动 {agent}，请检查本机安装和 PATH。") from None
    with process:
        output = [process.stdout.read()] if agent == "agy" and selected != "stream-json" else process.stdout
        for line in output:
            invocation.feed(line)
            if hasattr(sys.stdout, "buffer"):
                sys.stdout.buffer.write(line)
            else:
                sys.stdout.write(line.decode("utf-8", "replace"))
            sys.stdout.flush()
    records = invocation.finish(now(), process.returncode != 0)
    with usage._connect() as db:
        for record in records:
            usage._store_agent(db, row["item"], attribution, parent, record)
    if any(entry["tokens"] is None for entry in records):
        print(f"{agent} 未返回可核对的用量，已标记为未知。", file=sys.stderr)
    return process.returncode

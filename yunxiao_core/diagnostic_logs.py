"""Reduce untrusted application logs to bounded, structured troubleshooting evidence."""

from collections import Counter
import csv
from datetime import datetime, timezone
import gzip
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
import re
from zipfile import ZipFile


ENVIRONMENTS = {"uat": "uat", "test": "test", "测试": "test", "测试环境": "test",
                "prod": "production", "production": "production", "生产": "production",
                "生产环境": "production", "线上": "production"}
IDS = {
    "requestId": ("request_id", "requestId", "request.id", "http.request.id", "x-request-id"),
    "traceId": ("trace_id", "traceId", "trace.id", "langfuse_trace_id", "langfuse.trace.id"),
    "runId": ("run_id", "runId", "deerflow.run.id"),
    "threadId": ("thread_id", "threadId", "deerflow.thread.id"),
    "sessionId": ("session_id", "sessionId"),
}
FIELDS = {
    **IDS,
    "time": ("@timestamp", "timestamp", "ts", "time", "startTime"),
    "env": ("environment", "env", "service.environment", "deployment.environment", "trace.environment"),
    "app": ("service.name", "app", "service", "kubernetes.container.name"),
    "pod": ("kubernetes.pod.name", "kubernetes.pod_name", "pod"),
    "level": ("level", "log.level", "severity", "levelname"),
    "event": ("event.action", "event", "trace_event", "event_name"),
    "operation": ("trace_op", "operation"),
    "status": ("http.response.status_code", "http.status_code", "status_code", "statusCode", "status"),
    "durationMs": ("duration_ms", "latency_ms", "durationMs", "elapsed_ms"),
    "errorType": ("error.type", "exception.type", "error_type", "exception_type"),
    "commit": ("commit", "git.commit.id", "git_sha", "commit_sha"),
    "version": ("service.version", "version", "release"),
    "spanId": ("span_id", "spanId", "span.id"),
    "parentId": ("parent_span_id", "parentObservationId"),
    "logger": ("logger", "log.logger"),
}
LABEL = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,127}\Z")
TIME = re.compile(r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:[.,](\d+))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?")
KV = re.compile(r"""(?:^|[\s\[])([\w.-]{1,64})=["']?([a-zA-Z0-9_.:+-]{1,128})(?=["'\s,\]]|$)""")
LEVEL = re.compile(r"\b(DEBUG|INFO|WARN(?:ING)?|ERROR|CRITICAL|FATAL)\b")
SYNTRA_TEXT = re.compile(r"^\[\w+\] (syntra[\w.]*) \[([\w.:-]+)\]: ([\w.-]+)")
EXCEPTION = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]{0,62}(?:Error|Exception|Timeout)|OOMKilled)\b")
MAX_BYTES = 64 * 1024 * 1024
MAX_LINE = 1024 * 1024


def timestamp(value, default_zone=None):
    """Accept RFC3339 including kubectl's nanoseconds on Python 3.9."""
    if type(value) in (int, float):
        try:
            return datetime.fromtimestamp(value / 1000 if value >= 10**11 else value, timezone.utc)
        except (OSError, ValueError, OverflowError):
            return None
    match = TIME.fullmatch(str(value))
    if match:
        date, fraction, zone = match.groups()
        try:
            dt = datetime.fromisoformat(date + "." + (fraction or "")[:6].ljust(6, "0")
                                        + ("+00:00" if zone == "Z" else zone or ""))
            if dt.tzinfo or default_zone:
                return dt.replace(tzinfo=dt.tzinfo or default_zone).astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    return None


def utc(dt):
    return dt.isoformat().replace("+00:00", "Z")


def field(data, name):
    """Look up either dotted keys or the same path nested by the log collector."""
    while isinstance(data, dict):
        if name in data:
            return data[name]
        key, dot, name = name.partition(".")
        if not dot:
            break
        data = data.get(key)


def label(value):
    if type(value) in (str, int) and LABEL.fullmatch(str(value)):
        return str(value)


def _plain(text):
    values = dict(KV.findall(text))
    match = SYNTRA_TEXT.match(text)
    if match:
        logger, request, event = match.groups()
        values.update(app="syntra", logger=logger)
        if request not in ("None", "-"):
            values["request_id"] = request
        if "." in event:
            values["event"] = event
    match = LEVEL.search(text)
    if match:
        values.setdefault("level", match[1])
    return values


def _parse_line(text):
    text = text.strip()
    prefix = TIME.match(text)
    if prefix:
        text = text[prefix.end():].lstrip()
        text = re.sub(r"^(?:stdout|stderr) [FP] ", "", text)
    if text.startswith("{"):
        doc = json.loads(text)
    else:
        doc = _plain(text)
        doc["message"] = text
    if prefix:
        doc.setdefault("@timestamp", prefix[0])
    return doc


def _parts(doc):
    # Only descend into known logger envelopes, never request/response bodies.
    for key in ("syntra", "cf"):
        inner = doc.get(key)
        if isinstance(inner, dict):
            yield inner
        else:
            flat = {k[len(key) + 1:]: v for k, v in doc.items()
                    if isinstance(k, str) and k.startswith(key + ".")}
            if flat:
                yield flat
    yield doc


def _extract(parts, aliases):
    for obj in parts:
        for key in aliases:
            value = field(obj, key)
            if type(value) in (str, int, float) and value != "":
                return value


def normalize(doc, zone=None):
    """Return event metadata only. No raw messages, stack traces, payloads or query strings."""
    if not isinstance(doc, dict):
        return None
    if isinstance(doc.get("_source"), dict):
        doc = doc["_source"]
    parts = list(_parts(doc))
    # Collectors often preserve the container's JSON line as a string.
    for name in ("log", "message"):
        wrapped = doc.get(name)
        if isinstance(wrapped, str) and wrapped.lstrip().startswith("{"):
            try:
                inner = json.loads(wrapped)
            except (ValueError, RecursionError):
                continue
            if isinstance(inner, dict):
                parts.extend(_parts(inner))
                break
    raw = {name: _extract(parts, aliases) for name, aliases in FIELDS.items()}
    item = {}
    for key in (*IDS, "event", "operation", "logger", "app", "pod", "spanId", "parentId",
                "errorType", "version"):
        value = label(raw[key])
        if value:
            item[key] = value
    if "startTime" in doc and "traceId" in doc:
        for key, attr in (("spanId", "id"), ("type", "type"), ("event", "name")):
            if label(doc.get(attr)):
                item[key] = label(doc[attr])
        start, end = timestamp(doc["startTime"], zone), timestamp(doc.get("endTime"), zone)
        if start and end and end >= start:
            item["endTime"] = utc(end)
            item["durationMs"] = round((end - start).total_seconds() * 1000, 3)
    if "app" not in item and isinstance(doc.get("syntra"), dict):
        item["app"] = "syntra"
    level = str(raw["level"]).upper()
    if level in ("DEFAULT", "TRACE", "INFO", "DEBUG", "WARN", "WARNING", "ERROR", "FATAL", "CRITICAL"):
        item["level"] = level
    status = str(raw["status"])
    if re.fullmatch("[1-5][0-9]{2}", status):
        item["status"] = int(status)
    elif status.lower() in ("error", "failed", "failure", "success", "cancelled", "canceled"):
        item["outcome"] = status.lower()
    if raw["durationMs"] is not None:
        try:
            duration = float(raw["durationMs"])
            if math.isfinite(duration) and duration >= 0:
                item["durationMs"] = duration
        except (ValueError, OverflowError):
            pass
    if re.fullmatch(r"[\da-fA-F]{7,64}", str(raw["commit"])):
        item["commit"] = str(raw["commit"]).lower()
    if not item.get("errorType"):
        message = _extract(parts, ("exc", "exception", "statusMessage", "message", "msg"))
        match = EXCEPTION.search(str(message))
        if match:
            item["errorType"] = match[1]
    if not item:
        return None
    if (item.get("status", 0) >= 400 or level in ("ERROR", "FATAL", "CRITICAL")
            or status.lower() in ("error", "failed", "failure") or item.get("errorType")
            or re.search(r"(^|[._-])(failed|error|timeout)$", item.get("event", ""), re.I)):
        item["anomaly"] = True
    environments = {str(value).strip().casefold() for p in parts for key in FIELDS["env"]
                    if (value := field(p, key)) is not None and value != ""}
    return timestamp(raw["time"], zone), environments, item


def _documents(data):
    """Unwrap Elasticsearch search responses and Langfuse trace downloads."""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        raise ValueError("日志 JSON 结构无效。")
    if isinstance(data.get("hits"), dict) and isinstance(data["hits"].get("hits"), list):
        return data["hits"]["hits"]
    trace = data.get("trace", data)
    if isinstance(trace, dict) and isinstance(data.get("observations"), list):
        # Retain both tags so a conflicting child cannot change the trace's scope.
        return ({"traceId": trace.get("id"), **row, "trace.environment": trace.get("environment")}
                if isinstance(row, dict) and (not trace.get("id") or row.get("traceId", trace["id"]) == trace["id"])
                else None for row in data["observations"])
    if isinstance(data.get("meta"), dict) and isinstance(data.get("data"), list):
        return data["data"]
    return [data]


def read_lines(stream, emit, counts, prefix=""):
    line = 0
    while True:
        raw = stream.readline(MAX_LINE + 1)
        if not raw:
            break
        line += 1
        counts["bytes"] += len(raw)
        if counts["bytes"] > MAX_BYTES:
            counts["truncated"] += 1
            break
        if len(raw) > MAX_LINE:
            counts["oversize"] += 1
            while not raw.endswith(b"\n") and counts["bytes"] <= MAX_BYTES:
                raw = stream.readline(MAX_LINE + 1)
                if not raw:
                    break
                counts["bytes"] += len(raw)
            continue
        if raw.strip():
            try:
                doc = _parse_line(raw.decode("utf-8-sig"))
            except (ValueError, RecursionError):
                counts["unparsed"] += 1
                continue
            emit(doc, f"{prefix}L{line}")


def read_log(path, emit, counts):
    path = Path(path).expanduser()
    if not path.is_file():
        raise ValueError("请选择已下载的本地日志文件。")

    def read(stream, name, prefix=""):
        if name.lower().endswith((".json", ".csv")):
            raw = stream.read(min(16 * 1024 * 1024, MAX_BYTES - counts["bytes"]) + 1)
            counts["bytes"] += len(raw)
            if len(raw) > 16 * 1024 * 1024 or counts["bytes"] > MAX_BYTES:
                counts["truncated"] += 1
                return
            if name.lower().endswith(".csv"):
                rows = csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
                for row in rows:
                    emit(row, f"{prefix}L{rows.line_num}")
                return
            try:
                doc = json.loads(raw)
            except json.JSONDecodeError:
                # Some dashboards use .json for a stream of JSON lines.
                counts["bytes"] -= len(raw)
                read_lines(BytesIO(raw), emit, counts, prefix)
                return
            for index, row in enumerate(_documents(doc), 1):
                emit(row, f"{prefix}#{index}")
        else:
            read_lines(stream, emit, counts, prefix)

    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            for number, entry in enumerate(archive.infolist(), 1):
                if number > 64 or counts["bytes"] >= MAX_BYTES:
                    counts["truncated"] += 1
                    break
                if entry.is_dir():
                    continue
                # Read members directly, never extract attacker-controlled paths.
                with archive.open(entry) as stream:
                    read(stream, entry.filename, f"{number}/")
    elif path.suffix.lower() == ".gz":
        with gzip.open(path, "rb") as stream:
            read(stream, path.stem)
    else:
        with path.open("rb") as stream:
            read(stream, path.name)


class Timeline:
    """Merge independent sources without keeping large input logs in memory."""

    def __init__(self, env, selector, start, end, zone, limit):
        self.env = env
        self.selector = selector
        self.start, self.end, self.zone = start, end, zone
        self.limit = limit
        self.sources = []
        self.events = []
        self.first_anomaly = None
        self.slowest = None
        self.signals = Counter()

    def source(self, name, read):
        counts = Counter(matched=0)
        result = {"source": name, "counts": counts}
        self.sources.append(result)

        def emit(doc, ref, *, verified_tag=None):
            event = normalize(doc, self.zone)
            if event is None:
                counts["unparsed"] += 1
                return
            dt, envs, item = event
            if self.selector and item.get(self.selector[0]) != self.selector[1]:
                counts["otherId"] += 1
                return
            if any(ENVIRONMENTS.get(e, e) != self.env and e != verified_tag for e in envs):
                counts["otherEnvironment"] += 1
                return
            if dt is None:
                counts["missingTime"] += 1
                if self.start:
                    return
            elif self.start and not self.start <= dt < self.end:
                counts["outsideWindow"] += 1
                return
            if not envs and not verified_tag:
                counts["noEnvironmentTag"] += 1
            item.update(source=name, ref=ref, time=utc(dt) if dt else None)
            counts["matched"] += 1
            if item.get("anomaly"):
                counts["anomalies"] += 1
                self.signals[str(item.get("status") or item.get("level") or "error")] += 1
                if dt and (not self.first_anomaly or dt < self.first_anomaly[0]):
                    self.first_anomaly = (dt, item)
            if "durationMs" in item and (not self.slowest or item["durationMs"] > self.slowest["durationMs"]):
                self.slowest = item
            self.events.append((dt or datetime.max.replace(tzinfo=timezone.utc), item))
            if len(self.events) >= 2 * self.limit:
                self._trim()

        read(emit, counts)

    def _trim(self):
        self.events.sort(key=lambda pair: pair[0])
        del self.events[self.limit:]

    def report(self):
        self._trim()
        matched = sum(row["counts"]["matched"] for row in self.sources)
        failed = sum("error" in row for row in self.sources)
        gaps = ("truncated", "oversize", "unparsed", "missingTime", "partial")
        if failed == len(self.sources) and not matched:
            status = "unavailable"
        elif failed or any(row["counts"][key] for row in self.sources for key in gaps):
            status = "partial"
        else:
            status = "matched" if matched else "no_matches"
        return {"environment": self.env, "filter": dict([self.selector]) if self.selector else {},
                "start": utc(self.start) if self.start else None, "end": utc(self.end) if self.end else None,
                "status": status, "sources": self.sources, "matched": matched, "anomalies": self.signals,
                "firstObservedAnomaly": self.first_anomaly[1] if self.first_anomaly else None,
                "slowest": self.slowest, "timelineOmitted": matched - len(self.events),
                "timeline": [item for _, item in self.events]}

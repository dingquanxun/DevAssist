"""Offline rollups shared by the client and the team receiver."""

COUNTERS = {
    "input_tokens": "inputTokens",
    "cached_input_tokens": "cachedInputTokens",
    "cache_write_input_tokens": "cacheWriteInputTokens",
    "output_tokens": "outputTokens",
    "reasoning_output_tokens": "reasoningOutputTokens",
    "total_tokens": "totalTokens",
}


def add_counts(dst, counts):
    for key in COUNTERS.values():
        value = (counts or {}).get(key)
        if value is not None:
            dst[key] = (dst.get(key) or 0) + value
        elif key not in dst:
            dst[key] = None


def _add(groups, key, counts, partial):
    if key not in groups:
        groups[key] = {"tokens": {}, "recordCount": 0, "missingTokenRecords": 0, "partialTokenRecords": 0}
    row = groups[key]
    row["recordCount"] += 1
    row["missingTokenRecords"] += counts is None
    row["partialTokenRecords"] += partial
    add_counts(row["tokens"], counts)


class Breakdown:
    """A record contributes once to each view. The views must never be summed together."""

    def __init__(self):
        self.tokens = dict.fromkeys(COUNTERS.values())
        self.agents, self.models, self.pairs = {}, {}, {}
        self.agent_records = 0
        self.missing = 0
        self.partial = 0

    def add(self, event):
        agent = event.get("agent", "codex")
        counts = event["tokens"]
        self.agent_records += agent != "codex"
        self.missing += counts is None
        partial = counts is not None and bool(event["partial"])
        self.partial += partial
        add_counts(self.tokens, counts)
        _add(self.agents, (agent,), counts, partial)
        models = event["models"]
        # Old multi-model turns have no reliable split. Never multiply their total.
        split = event.get("modelUsage") or [{
            "model": models[0] if len(models) == 1 else None, "tokens": counts}]
        for part in split:
            model = part["model"]
            _add(self.models, (model,), part["tokens"], partial)
            _add(self.pairs, (agent, model), part["tokens"], partial)

    @staticmethod
    def _rows(groups, *labels):
        for key in sorted(groups, key=lambda values: tuple(x or "" for x in values)):
            row = groups[key]
            yield dict(row, **dict(zip(labels, key)), totalTokens=row["tokens"]["totalTokens"])

    def result(self):
        return {"tokens": self.tokens, "totalTokens": self.tokens["totalTokens"],
                "agentRecords": self.agent_records, "missingTokenRecords": self.missing,
                "partialTokenRecords": self.partial,
                "byAgent": list(self._rows(self.agents, "agent")),
                "byModel": list(self._rows(self.models, "model")),
                "byAgentModel": list(self._rows(self.pairs, "agent", "model"))}


class UserTotals:
    """Keep nested agent usage, but never add its runtime to the caller's wall time."""

    def __init__(self):
        self.groups = {}
        self.named_at = {}

    def add(self, scope, turn):
        user = turn.get("yunxiaoUserId")
        key = (scope, user)
        if key not in self.groups:
            self.groups[key] = ({
                "scope": scope, "yunxiaoUserId": user, "organizationName": None,
                "deviceIds": set(), "turnCount": 0, "durationMs": None,
                "missingDurationTurns": 0, "missingTokenTurns": 0, "partialTokenTurns": 0,
            }, Breakdown())
        row, breakdown = self.groups[key]
        breakdown.add(turn)
        if turn.get("deviceId"):
            row["deviceIds"].add(turn["deviceId"])
        started = turn.get("startedAtMs") or 0
        if turn.get("organizationName") and started >= self.named_at.get(key, 0):
            row["organizationName"] = turn["organizationName"]
            self.named_at[key] = started
        if turn.get("parentEventId"):
            return
        row["turnCount"] += 1
        row["partialTokenTurns"] += bool(turn["partial"])
        row["missingTokenTurns"] += turn["tokens"] is None
        if turn["durationMs"] is None:
            row["missingDurationTurns"] += 1
        else:
            row["durationMs"] = (row["durationMs"] or 0) + turn["durationMs"]

    def rows(self):
        for key in sorted(self.groups, key=lambda k: (k[0], k[1] is None, k[1])):
            row, breakdown = self.groups[key]
            yield dict(row, deviceIds=sorted(row["deviceIds"]), **breakdown.result())

"""A trusted background UserPromptSubmit hook. Never inspect the prompt or business directory."""
import json
from pathlib import Path
import sys


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from yunxiao_core.plugin_update import daily
    message = daily()
    if not message:
        return {}
    return {"systemMessage": message, "hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit",
        "additionalContext": message + " 用户明确同意后用 $devassist:update 核对待确认版本再升级。不要打断当前任务。"}}


if __name__ == "__main__":
    try:
        result = main()
    except Exception:
        result = {}  # Offline, busy or unavailable. Never prevent a user turn.
    print(json.dumps(result, ensure_ascii=False))

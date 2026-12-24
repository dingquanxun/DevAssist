"""Quietly checkpoint metadata for an already-linked Codex conversation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def main():
    root = Path(__file__).resolve().parents[1]
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    if not (home / "devassist" / "usage.sqlite3").is_file():
        return
    sys.path.insert(0, str(root))
    from yunxiao_core.task_usage import sync_hook
    if len(sys.argv) == 3 and sys.argv[1] == "--flush":
        from yunxiao_core.usage_upload import upload
        # Stop can precede the last task_complete write. Check after the hook returns.
        if sys.argv[2]:
            time.sleep(1)
            sync_hook(sys.argv[2])
        upload(automatic=True)
        return
    event = json.load(sys.stdin)
    if not isinstance(event, dict) or event.get("hook_event_name") not in (
        "UserPromptSubmit", "Stop", "Interrupt", "SessionEnd",
    ):
        return
    session = event.get("session_id")
    closing = event["hook_event_name"] != "UserPromptSubmit"
    if sync_hook(session, finishing=closing):
        subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()),
                          "--flush", session if closing else ""],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # A missed checkpoint is retried at the next sync. Never block a user turn.
        pass
    print("{}")

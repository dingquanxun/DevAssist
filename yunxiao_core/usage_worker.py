"""Run one bounded team delivery after a normal DevAssist workflow command."""

from pathlib import Path
import subprocess
import sys
import time


def schedule(result):
    item = result.get("workitem")
    if not item or not item.get("scope"):
        return
    from . import task_usage, usage_service
    try:
        if not task_usage._database().is_file():
            return
        with task_usage._connect(hook=True) as db:
            if not db.execute("""SELECT 1 FROM upload_config,upload_preference
                                 WHERE scope=? AND choice IN ('pending','registered')""",
                              (item["scope"],)).fetchone() and not db.execute(
                    "SELECT 1 FROM upload_discovery WHERE endpoint=? AND scope=?",
                    (usage_service.SERVICE_URL, item["scope"])).fetchone():
                return
        mode = "finish" if result.get("stoppingAfterTurn") else "checkpoint"
        subprocess.Popen([sys.executable, "-I", "-B", str(Path(__file__).resolve()), mode],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except task_usage.ERRORS:
        # Delivery must never change the outcome of a task. The next checkpoint retries.
        pass


def checkpoint(finishing):
    from yunxiao_core import task_usage
    from yunxiao_core.usage_upload import upload
    upload(automatic=True, reconcile=True)
    if not finishing:
        return
    # Only wait for the specific last turn requested by stop --after-turn.
    # Never install a permanent watcher. A future workflow also catches up.
    session = task_usage.current_session()
    for delay in (2, 4, 8, 16, 30, 60):
        time.sleep(delay)
        if not task_usage._database().is_file():
            return
        with task_usage._connect(hook=True) as db:
            if not db.execute("""SELECT 1 FROM sessions s JOIN items i ON i.key=s.item
                                  JOIN upload_config c ON c.scope=i.scope
                                  JOIN upload_preference p ON p.choice IN ('pending','registered')
                                  WHERE s.session=?""", (session,)).fetchone():
                return
            state = task_usage._sync(db, session)
        if not state or not state.get("stopAfterTurn"):
            upload(automatic=True)
            return


if __name__ == "__main__" and sys.argv[1:] in (["checkpoint"], ["finish"], ["retry"]):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from yunxiao_core import usage_schedule, usage_service, usage_upload
    if sys.argv[1] == "retry":
        if usage_service.SERVICE_URL:
            usage_upload.upload(automatic=True, reconcile=True, scheduled=True)
    else:
        try:
            checkpoint(sys.argv[1] == "finish")
        finally:
            state = usage_upload.status()
            if state.get("registration") and state.get("endpoint") == usage_service.SERVICE_URL:
                usage_schedule.ensure()

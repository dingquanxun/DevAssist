"""The only automatic receiver setting, shipped with the ordinary GitHub plugin."""

import time

from .usage_wire import valid_scope


# Release maintainers set this once, after the team HTTPS service is available.
# An empty value intentionally disables discovery, registration and scheduled delivery.
SERVICE_URL = ""


def note_start(db, scope, turn):
    """Persist the first eligible turn even when the service is currently offline."""
    if not SERVICE_URL or not valid_scope(scope):
        return
    since = (turn or {}).get("startedAtMs") or time.time_ns() // 1_000_000
    db.execute("""INSERT OR IGNORE INTO upload_discovery(endpoint,scope,since_ms,record_floor)
                  SELECT ?,?,?,(SELECT COALESCE(MAX(rowid),0) FROM turns)
                  WHERE NOT EXISTS (SELECT 1 FROM upload_config)
                  AND NOT EXISTS (SELECT 1 FROM upload_preference WHERE choice='disabled')""",
               (SERVICE_URL, scope, since))

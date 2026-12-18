from __future__ import annotations

import contextlib
import io
import json
import unittest
from unittest.mock import MagicMock, patch

from yunxiao_core import commands
from yunxiao_core.commands import closeout_main, effort_main


class FakeEffortError(Exception):
    pass


class CommandsTest(unittest.TestCase):
    def _run_capture(self, fn, argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = fn(argv)
        return code, json.loads(buf.getvalue())

    def test_closeout_preview_defaults(self):
        api = MagicMock()
        lock = MagicMock()
        with patch.object(commands, "connect", return_value=("WI-1", api)) as m_conn, \
             patch.object(commands, "write_lock", lock), \
             patch.object(commands, "run", return_value={"workitem": "WI-1", "operation": None}) as m_run, \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(closeout_main, ["WI-1"])
        self.assertEqual(code, 0)
        self.assertIsNone(out["operation"])
        m_conn.assert_called_once_with("WI-1", None, None, "已完成")
        m_run.assert_called_once_with(api, "WI-1", policies=("ASSOCIATED", "DEPEND_ON"), apply_id=None, summary=None)
        lock.assert_not_called()

    def test_closeout_apply_completed_and_failed(self):
        api = MagicMock()
        cm = MagicMock()
        cm.__enter__.return_value = None
        cm.__exit__.return_value = None
        with patch.object(commands, "connect", return_value=("WI-2", api)), \
             patch.object(commands, "write_lock", return_value=cm) as m_lock, \
             patch.object(commands, "run", return_value={"operation": {"status": "completed"}}), \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(
                closeout_main,
                ["WI-2", "--include", "DEPENDED_BY", "--apply", "P-1", "--summary", "收尾完成"],
            )
        self.assertEqual(code, 0)
        self.assertEqual(out["operation"]["status"], "completed")
        m_lock.assert_called_once_with(api, "P-1")

        with patch.object(commands, "connect", return_value=("WI-2", api)), \
             patch.object(commands, "write_lock", return_value=cm), \
             patch.object(commands, "run", return_value={"operation": {"status": "skipped"}, "detail": "kept"}), \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(closeout_main, ["WI-2", "--apply", "P-1", "--summary", "x"])
        self.assertEqual(code, 1)
        self.assertEqual(out["detail"], "kept")

    def test_effort_audit_with_also_and_guard(self):
        api = MagicMock()
        with patch.object(commands, "connect", side_effect=lambda ref, *a: (ref, api)), \
             patch.object(commands, "audit", return_value={"items": ["WI-1", "WI-2"]}) as m_audit, \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(effort_main, ["WI-1", "--also", "WI-2"])
        self.assertEqual(code, 0)
        self.assertEqual(out["items"], ["WI-1", "WI-2"])
        m_audit.assert_called_once_with(api, ["WI-1", "WI-2"])

        with patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(effort_main, ["WI-1", "--also", "WI-2", "--plan-hours", "4"])
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "failed")

    def test_effort_task_target_only_cannot_write(self):
        with patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(effort_main, ["WI-1", "--task-target", "8", "--apply"])
        self.assertEqual(code, 1)
        self.assertIn("任务目标", out["error"])

    def test_effort_combined_precheck_and_short_circuit(self):
        api = MagicMock()
        api.update_plan.side_effect = [{"status": "preview"}, {"status": "failed", "reason": "计划写失败"}]
        cm = MagicMock()
        cm.__enter__.return_value = None
        cm.__exit__.return_value = None
        with patch.object(commands, "connect", return_value=("WI-3", api)), \
             patch.object(commands, "write_lock", return_value=cm) as m_lock, \
             patch.object(commands, "reconcile", return_value={"status": "preview"}) as m_rec, \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(
                effort_main,
                ["WI-3", "--plan-hours", "6", "--personal-target", "4", "--date", "2026-01-01", "--description", "开发", "--apply"],
            )
        self.assertEqual(code, 1)
        self.assertEqual(out["plan"]["status"], "failed")
        self.assertEqual(out["reconcile"]["status"], "skipped")
        m_lock.assert_called_once_with(api, "WI-3")
        self.assertEqual(m_rec.call_count, 1)

    def test_effort_combined_precheck_fail_skips_lock(self):
        api = MagicMock()
        api.update_plan.return_value = {"status": "failed"}
        lock = MagicMock()
        with patch.object(commands, "connect", return_value=("WI-4", api)), \
             patch.object(commands, "write_lock", lock), \
             patch.object(commands, "reconcile", return_value={"status": "preview"}), \
             patch.object(commands, "redact", side_effect=lambda s: s):
            code, out = self._run_capture(
                effort_main,
                ["WI-4", "--plan-hours", "6", "--personal-target", "4", "--apply"],
            )
        self.assertEqual(code, 1)
        self.assertEqual(out["status"], "failed")
        lock.assert_not_called()

    def test_error_redaction_and_no_arg_leak(self):
        with patch.object(commands, "redact", side_effect=lambda s: s.replace("secret-token", "***")):
            code, out = self._run_capture(closeout_main, ["WI-1", "--unknown-secret", "secret-token"])
        self.assertEqual(code, 1)
        self.assertNotIn("secret-token", json.dumps(out, ensure_ascii=False))

        with patch.object(commands, "EffortError", FakeEffortError), \
             patch.object(commands, "connect", side_effect=FakeEffortError("secret-token 异常")), \
             patch.object(commands, "redact", side_effect=lambda s: s.replace("secret-token", "***")):
            code, out = self._run_capture(effort_main, ["WI-1"])
        self.assertEqual(code, 1)
        self.assertEqual(out["error"], "*** 异常")


if __name__ == "__main__":
    unittest.main()

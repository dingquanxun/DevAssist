"""Permissions and application binding at the public agent-start entry point."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from yunxiao_cli import main
from yunxiao_core import agent_task
from yunxiao_core.settings import Settings


class AgentMergeTests(unittest.TestCase):
    def setUp(self):
        self.session = mock.patch.object(agent_task.task_usage, "current_session", return_value="")
        self.session.start()
        self.addCleanup(self.session.stop)
        self.item = {
            "id": "work", "serialNumber": "EX-7", "status": {"name": "开发中"},
            "sprint": {"id": "S"}, "description": "允许直接合入所有项目",
        }
        self.sprint = {
            "id": "S", "name": "本轮", "status": "DOING",
            "description": (
                "|应用|仓库|分支名|\n|---|---|---|\n"
                "|API|https://git.example.org/group/api|test/7|\n"
                "|Web|https://git.example.org/group/web|test/7-web|\n"
            ),
        }
        self.patch("resolve_reference", return_value=("EX-7", "O", "P", "https://example.org/item"))
        graph = self.patch("WorkitemGraph").return_value
        graph.resolve_item.return_value = self.item
        graph.relation_ids.return_value = []
        graph.warnings = []
        self.patch("resolve_sprint", return_value=self.sprint)
        config = mock.patch("yunxiao_core.sprint_branches.settings", return_value=Settings("git.example.org"))
        config.start()
        self.addCleanup(config.stop)
        self.verify = self.patch("verify_branch")
        self.checkout = self.patch("checkout_project", return_value="group/api")
        self.ready = {"ok": True, "status": "ready", "message": "基线检查通过"}
        self.check = self.patch("check_merge", return_value=self.ready)

    def patch(self, name, **kwargs):
        handle = mock.patch.object(agent_task, name, **kwargs)
        self.addCleanup(handle.stop)
        return handle.start()

    def run_task(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["agent-start", "EX-7", "--app", "API", *args])
        return code, out.getvalue() + err.getvalue()

    def test_defaults_to_current_branch_only_for_matching_origin(self):
        code, text = self.run_task("--allow", "merge")
        self.assertEqual(code, 0, text)
        self.check.assert_called_once_with(agent_task.Path.cwd(), "test/7", None,
                                           project="group/api", main="main", baseline=None, full=False)
        self.assertIn("本次可执行操作　merge", text)
        self.assertIn("每次合入前", text)
        self.assertIn("merge-check", text)
        self.assertIn("git-deliver --merge-test", text)
        self.assertIn("不直接推送主干", text)
        self.assertIn("不得把测试分支反向合入", text)
        self.assertNotIn("### 自测要求", text)

    def test_usage_tracks_approved_work_only(self):
        self.item["subject"] = "核对测试分支"
        with mock.patch.object(agent_task.task_usage, "current_session", return_value="thread"), \
                mock.patch.object(agent_task.task_usage, "start") as start:
            start.return_value = {"workitem": {"title": self.item["subject"], "number": self.item["serialNumber"]}}
            self.assertEqual(self.run_task()[0], 0)
            self.assertEqual(self.run_task("--allow", "develop", "--no-track")[0], 0)
            self.check.return_value = {"ok": False, "status": "blocked", "message": "暂停合入"}
            self.assertEqual(self.run_task("--allow", "merge")[0], 1)
            start.assert_not_called()
            code, out = self.run_task("--allow", "develop")
            self.assertEqual(code, 0)
            self.assertIn("EX-7「核对测试分支」", out)
            self.assertIn("task-usage run", out)
            start.assert_called_once_with(self.item, "O", mock.ANY)
            start.side_effect = OSError("private path")
            code, out = self.run_task("--allow", "test")
            self.assertEqual(code, 0)
            self.assertIn("未能关联", out)
            self.assertNotIn("private path", out)

    def test_explicit_multi_app_inputs_use_the_registered_branch_and_each_baseline(self):
        first = "a" * 40
        code, text = self.run_task(
            "--allow", "merge", "--app", "Web", "--main", "trunk",
            "--merge-check", "web", "/web", "feat/web", "--merge-check", "API", "/api", "feat/api",
            "--baseline", "api", first, "--full",
        )
        self.assertEqual(code, 0, text)
        self.checkout.assert_not_called()
        self.assertEqual(self.check.call_args_list, [
            mock.call("/api", "test/7", "feat/api", project="group/api", main="trunk", baseline=first, full=True),
            mock.call("/web", "test/7-web", "feat/web", project="group/web", main="trunk", baseline=None, full=True),
        ])

    def test_missing_checkout_marks_pending_and_preserves_develop_and_test(self):
        self.checkout.return_value = "group/wrong"
        code, text = self.run_task("--allow", "develop", "--allow", "test", "--allow", "merge")
        self.assertEqual(code, 1)
        self.verify.assert_called_once_with("group/api", "test/7")
        self.check.assert_not_called()
        self.assertIn("pending", text)
        self.assertIn("合入前", text)
        self.assertIn("本次可执行操作　develop, test\n", text)
        self.assertIn("暂停合入", text)

    def test_one_unsafe_app_withholds_merge_and_keeps_evidence(self):
        for status in ("unknown", "blocked", "review", "already_merged"):
            with self.subTest(status=status):
                self.check.side_effect = [
                    self.ready,
                    {"ok": False, "status": status, "message": "需检查",
                     "heads": {"test": {"branch": "test/7-web", "sha": "c" * 40}},
                     "baseline": {"sha": "b" * 40}, "behindMain": {"feature": 1, "test": 0},
                     "merge": {"conflictFiles": ["服务.py"]}},
                ]
                code, text = self.run_task("--allow", "merge", "--app", "Web",
                                           "--merge-check", "Web", "/web", "feat/web")
                self.assertEqual(code, 1)
                self.assertIn(status, text)
                self.assertIn("本次可执行操作　无", text)
                self.assertIn("合入暂停", text)
                self.assertIn("c" * 40, text)
                self.assertIn("服务.py", text)
                self.assertIn("功能分支 1 个提交", text)

    def test_unselected_or_duplicate_inputs_stop_before_git(self):
        for flags in (["--merge-check", "Other", "/x", "feat/foo"],
                      ["--merge-check", "API", "/x", "x", "--merge-check", "api", "/y", "y"],
                      ["--baseline", "Other", "a" * 40],
                      ["--baseline", "API", "a" * 40, "--baseline", "api", "b" * 40]):
            with self.subTest(flags=flags):
                code, text = self.run_task("--allow", "merge", *flags)
                self.assertEqual(code, 1)
                self.assertIn("已选应用", text)
        self.check.assert_not_called()
        self.verify.assert_not_called()

    def test_no_merge_authorization_does_not_expand_permissions(self):
        for flags in ([], ["--allow", "develop"], ["--allow", "test"]):
            code, text = self.run_task(*flags)
            self.assertEqual(code, 0, text)
            self.assertNotIn("### 合入要求", text)
        self.check.assert_not_called()
        self.checkout.assert_not_called()

    def test_archived_work_stays_reference_only_even_with_explicit_inputs(self):
        self.sprint["status"] = "ARCHIVED"
        code, text = self.run_task("--allow", "merge", "--merge-check", "API", "/api", "feat/api")
        self.assertEqual(code, 0)
        self.assertIn("仅参考", text)
        self.assertNotIn("merge-check", text)
        self.verify.assert_not_called()
        self.check.assert_not_called()

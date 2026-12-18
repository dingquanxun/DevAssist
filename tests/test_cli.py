import contextlib
import io
import json
import os
import subprocess
import unittest
from unittest import mock

from yunxiao_cli import main


def _opt(cmd, flag):
    if flag in cmd:
        idx = cmd.index(flag)
        if idx + 1 < len(cmd):
            return cmd[idx + 1]
    return None


def _fake_run(cmd, **kwargs):
    if not isinstance(cmd, list) or len(cmd) < 3 or cmd[:2] != ["aliyun", "devops"]:
        raise AssertionError(f"未知外部命令: {cmd!r}")
    action = cmd[2]
    if action == "base-get-user-by-token":
        data = {"id": "me"}
    elif action == "projex-search-workitems":
        data = [{"id": k, "sprint": {"id": "S"}} for k in ("unreadable", "T")]
    elif action == "projex-get-workitem":
        wid = _opt(cmd, "--id")
        if wid == "unreadable":
            return subprocess.CompletedProcess(cmd, 1, "", "permission denied")
        if wid in ("T", "EX-1"):
            data = {
                "id": "T",
                "serialNumber": "EX-1",
                "categoryId": "Task",
                "parentId": "R",
                "subject": "子项",
                "status": {"id": "d", "name": "已完成"},
                "space": {"id": "P"},
                "workitemType": {"id": "task"},
                "sprint": {"id": "S"},
                "formatType": "RICHTEXT",
                "description": "<div><br></div>",
                "customFieldValues": [
                    {"fieldName": "实际工时", "values": [{"displayValue": "4"}]}
                ],
            }
        elif wid in ("R", "EX-2"):
            data = {
                "id": "R",
                "serialNumber": "EX-2",
                "categoryId": "Req",
                "parentId": "",
                "subject": "父项",
                "status": {"id": "o", "name": "待处理"},
                "space": {"id": "P"},
                "workitemType": {"id": "req"},
                "sprint": {"id": "S"},
                "formatType": "MARKDOWN",
                "description": "验收条件：导出成功",
                "customFieldValues": [],
            }
        else:
            raise AssertionError(f"未知工作项ID: {wid!r}")
    elif action == "projex-get-sprint":
        data = {"id": "S", "status": "ARCHIVED", "name": "旧版"}
    elif action == "projex-get-workitem-workflow":
        data = {
            "statuses": [
                {"id": "d", "name": "已完成"},
                {"id": "o", "name": "待处理"},
            ]
        }
    elif action == "projex-list-workitem-relation-records":
        wid = _opt(cmd, "--id")
        rel = _opt(cmd, "--relation-type")
        if wid == "R" and rel == "SUB":
            data = [{"resourceId": "T", "resourceType": "Task"}]
        elif wid == "T" and rel == "PARENT":
            data = [{"resourceId": "R", "resourceType": "Req"}]
        else:
            data = []
    elif action == "projex-list-effort-records":
        data = [
            {
                "id": "A",
                "owner": {"id": "other"},
                "gmtStart": "2026-01-01",
                "gmtEnd": "2026-01-01",
                "actualTime": 4,
                "description": "x",
            }
        ]
    else:
        raise AssertionError(f"未模拟的命令: {cmd!r}")
    return subprocess.CompletedProcess(cmd, 0, json.dumps(data, ensure_ascii=False), "")


class TestCliEndToEnd(unittest.TestCase):
    def _run_cli(self, argv):
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("subprocess.run", side_effect=_fake_run):
                with contextlib.redirect_stdout(buf):
                    code = main(argv)
        return code, buf.getvalue()

    def test_agent_start_archived_reference_only(self):
        code, out = self._run_cli(["agent-start", "EX-1", "--allow", "merge"])
        self.assertEqual(code, 0, "已归档任务 agent-start 应正常退出")
        self.assertIn("EX-2", out, "应包含父项编号 EX-2")
        self.assertIn("> 导出成功", out, "应包含父项验收依据")
        self.assertNotIn("交付要求", out, "已归档仅参考时不应包含交付要求")
        self.assertNotIn("远程", out, "已归档仅参考时不应要求核查远程分支")

    def test_closeout_reports_eligible_parent(self):
        code, out = self._run_cli(["closeout", "T"])
        self.assertEqual(code, 0, "closeout 应正常退出")
        payload = json.loads(out)
        candidates = payload.get("candidates", [])
        matched = [c for c in candidates if c.get("id") == "R"]
        self.assertTrue(matched, "candidates 中应包含父节点 R")
        self.assertTrue(matched[0].get("eligible"), "父节点 R 应标记为 eligible=True")

    def test_sprint_effort_partial_access_and_overlapping_sources(self):
        code, out = self._run_cli([
            "sprint-items", "--sprint-id", "S", "--project", "P", "--program", "G", "--effort",
        ])
        self.assertEqual(code, 0)
        report = json.loads(out)["effort"]
        self.assertFalse(report["complete"])
        self.assertEqual(len(report["items"]), 2)
        self.assertEqual(report["items"][0]["errors"][0]["type"], "读取失败")
        self.assertEqual(report["selfTotal"]["actual"], "4")

    def test_effort_preview_planned_hours(self):
        argv = [
            "effort",
            "EX-1",
            "--personal-target",
            "6",
            "--task-target",
            "10",
            "--date",
            "2026-01-02",
            "--description",
            "y",
        ]
        code, out = self._run_cli(argv)
        self.assertEqual(code, 0, "effort 预览应正常退出")
        payload = json.loads(out)
        self.assertEqual(payload.get("planned"), "6", "预览计划工时应为 6")


if __name__ == "__main__":
    unittest.main()

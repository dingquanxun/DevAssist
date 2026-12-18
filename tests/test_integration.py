from types import SimpleNamespace
import unittest
from unittest.mock import patch

from yunxiao_core import sprint_query as sq
from yunxiao_core import workitem_context as wc


def _make_sprint_args(workitem=None):
    return SimpleNamespace(
        sprint_id="S",
        project_id="P",
        organization_id=None,
        app=[],
        source_project=[],
        program=[],
        workitem=workitem,
        checkout=[],
        jenkins_job=[],
    )


def _extract_node_ids(items):
    if isinstance(items, dict):
        return set(items.keys())
    return {item["id"] for item in items}


class SprintQueryIntegrationTest(unittest.TestCase):
    def _run_sprint_detail_case(self, workitem, git_error):
        branch = SimpleNamespace(
            application="web",
            repository_url="https://example.invalid/team/web",
            branch="test_1",
            branch_url="https://example.invalid/branch",
            project="team/web",
        )
        items = [
            {
                "id": "a",
                "serialNumber": "PROJ-1",
                "space": {"id": "P"},
                "categoryId": "Task",
            }
        ]
        related_payload = [
            {
                "id": "c",
                "content": "测试环境构建 | web | test_1 | UAT | 361",
            }
        ]
        verify_kwargs = (
            {"side_effect": RuntimeError("Git 校验失败")}
            if git_error
            else {"return_value": SimpleNamespace(commit="a" * 40, source="git")}
        )

        with (
            patch.object(sq, "get_sprint", return_value={"id": "S", "description": ""}),
            patch.object(sq, "select_branches", return_value=[branch]),
            patch.object(sq, "sprint_items", return_value=items),
            patch.object(sq, "verify_branch", **verify_kwargs),
            patch.object(sq, "branch_history", return_value=("a" * 40, [], "fake")),
            patch.object(sq, "jenkins_builds", return_value=[]),
            patch.object(sq, "related_records", return_value=related_payload) as related_mock,
        ):
            result = sq.sprint_detail(_make_sprint_args(workitem=workitem))

        self.assertEqual(
            result["testEnvironmentBuilds"][0]["buildNumber"],
            "361",
            "应解析出测试环境构建号 361",
        )
        self.assertEqual(related_mock.call_count, 1, "关联记录应仅读取一次")
        if git_error:
            self.assertTrue(
                result["branches"][0]["warnings"],
                "Git 校验异常时分支 warnings 应非空",
            )

    def test_sprint_detail_git_error_and_success(self):
        for git_error in (True, False):
            for workitem in (["PROJ-1"], None):
                with self.subTest(git_error=git_error, workitem=workitem):
                    self._run_sprint_detail_case(workitem=workitem, git_error=git_error)

    def test_list_sprints_status_fallback(self):
        fallback_page = [
            {"id": "S1", "status": "DOING"},
            {"id": "S2", "status": "DOING"},
            {"id": "S3", "status": "DOING"},
            {"id": "S4", "status": "ARCHIVED"},
        ]
        with patch.object(sq, "sprint_pages", side_effect=[[], [fallback_page]]):
            result = sq.list_sprints("P", None, "DOING")

        self.assertTrue(result["statusFallback"], "首次查询为空后应触发状态回退")
        self.assertEqual(len(result["sprints"]), 3, "过滤后应仅保留三个 DOING 迭代")
        self.assertEqual(
            [item["id"] for item in result["sprints"]],
            ["S1", "S2", "S3"],
        )


class WorkitemContextIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.nodes = {
            "R": {"id": "R", "categoryId": "Req"},
            "T": {"id": "T", "categoryId": "Task", "parentId": "R"},
            "B": {"id": "B", "categoryId": "Req"},
        }

    def _mock_get_workitem(self, item_id, org):
        return dict(self.nodes[item_id])

    def _mock_related_records(self, org, op, item_id, warnings, *args):
        if item_id != "R" or not args:
            return []
        relation = args[-1]
        if relation == "SUB":
            return [{"id": "rel-sub", "resourceId": "T", "resourceType": "Task"}]
        if relation == "ASSOCIATED":
            return [{"id": "rel-assoc", "resourceId": "B", "resourceType": "Req"}]
        return []

    def test_workitem_graph_complete_from_req_and_task(self):
        with (
            patch.object(wc, "get_workitem", side_effect=self._mock_get_workitem),
            patch.object(wc, "related_records", side_effect=self._mock_related_records),
        ):
            for start_id in ("R", "T"):
                with self.subTest(start_id=start_id):
                    graph = wc.WorkitemGraph(None)
                    anchor_id, items = graph.read(dict(self.nodes[start_id]))

                    self.assertEqual(anchor_id, "R", "锚点应收敛到父需求 R")
                    self.assertEqual(
                        _extract_node_ids(items),
                        {"R", "T", "B"},
                        "图节点集应包含 R/T/B",
                    )
                    self.assertIn(("R", "T", "SUB"), graph.edges)
                    self.assertIn(("R", "B", "ASSOCIATED"), graph.edges)
                    self.assertTrue(graph.complete, "无告警时图应标记为完整")

    def test_workitem_graph_incomplete_on_permission_warning(self):
        def related_with_permission_warning(org, op, item_id, warnings, *args):
            warnings.append("无权限访问关联记录")
            return self._mock_related_records(org, op, item_id, warnings, *args)

        with (
            patch.object(wc, "get_workitem", side_effect=self._mock_get_workitem),
            patch.object(wc, "related_records", side_effect=related_with_permission_warning),
        ):
            graph = wc.WorkitemGraph(None)
            graph.read(dict(self.nodes["R"]))

        self.assertFalse(graph.complete, "存在无权限告警时图应标记为不完整")


if __name__ == "__main__":
    unittest.main()

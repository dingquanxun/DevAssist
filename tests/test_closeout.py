import unittest

from yunxiao_core.closeout import run


class FakeAPI:
    def __init__(self):
        self.items = {
            "T": self.item("T", "T-1", "主题", None),
            "R": self.item("R", "R-1", "需求", "T"),
            "B": self.item("B", "B-1", "缺陷", "R", "DONE"),
            "D": self.item("D", "D-1", "另一迭代", None, "DONE"),
        }
        self.relations = {
            ("T", "PARENT"): [], ("R", "PARENT"): ["T"],
            ("B", "PARENT"): ["R"], ("D", "PARENT"): [],
            ("T", "SUB"): ["R"], ("R", "SUB"): ["B"],
            ("B", "SUB"): [], ("D", "SUB"): [],
            ("T", "ASSOCIATED"): ["R"],
            ("R", "ASSOCIATED"): ["R", "T", "B", "D", "D"],
            ("B", "ASSOCIATED"): ["R"],
            ("D", "ASSOCIATED"): ["R"],
        }
        self.comment_values = []
        self.posts = []
        self.status_calls = []
        self.comments_calls = 0
        self.get_counts = {}
        self.on_get = None
        self.post_mode = None
        self.status_error = None
        self.comment_fail_at = None

    @staticmethod
    def item(item_id, serial, subject, parent, status="OPEN"):
        value = {
            "id": item_id, "serialNumber": serial, "subject": subject,
            "categoryId": "category", "space": {"id": serial[0]},
            "workitemType": {"id": "workflow"}, "status": {"id": status},
        }
        if parent is not None:
            value["parentId"] = parent
        return value

    def get(self, item_id):
        self.get_counts[item_id] = self.get_counts.get(item_id, 0) + 1
        if self.on_get:
            self.on_get(item_id, self.get_counts[item_id])
        if item_id not in self.items:
            raise RuntimeError("事项不存在")
        return self.items[item_id]

    def related(self, item_id, kind):
        return list(self.relations.get((item_id, kind), []))

    def url(self, item):
        return "https://example.test/items/" + item["id"]

    def done_id(self, item):
        if item["workitemType"]["id"] != "workflow":
            raise RuntimeError("工作流未知")
        return "DONE"

    def comments(self, item_id):
        self.comments_calls += 1
        if self.comment_fail_at == self.comments_calls:
            raise RuntimeError("评论回读失败")
        return [dict(value) for value in self.comment_values]

    def post(self, item_id, text):
        self.posts.append((item_id, text))
        if self.post_mode == "permission":
            raise RuntimeError("权限不足")
        self.comment_values.append({"id": "comment-1", "content": text})
        if self.post_mode == "timeout":
            raise TimeoutError("发布超时")

    def set_status(self, item_id, target_id):
        self.status_calls.append((item_id, target_id))
        if self.status_error:
            raise self.status_error
        self.items[item_id]["status"]["id"] = target_id


def candidate(report, item_id):
    return next(value for value in report["candidates"] if value["id"] == item_id)


class CloseoutTests(unittest.TestCase):
    def assert_no_writes(self, api):
        self.assertEqual(api.posts, [])
        self.assertEqual(api.status_calls, [])
        self.assertEqual(api.comments_calls, 0)

    def test_precheck_tree_relations_and_no_writes(self):
        api = FakeAPI()
        report = run(api, "B")
        self.assertTrue(report["ok"])
        self.assertEqual([c["id"] for c in report["candidates"]], ["R", "T"])
        r = candidate(report, "R")
        self.assertTrue(r["eligible"])
        self.assertEqual(r["completed"], 2)
        self.assertEqual(r["childCount"], 1)
        self.assertEqual(r["incomplete"], [])
        self.assertEqual(candidate(report, "T")["incompleteSerialNumbers"], ["R-1"])
        self.assertNotIn("B", [c["id"] for c in report["candidates"]])
        self.assert_no_writes(api)

    def test_selected_item_with_children_is_candidate(self):
        report = run(FakeAPI(), "R")
        self.assertIn("R", [c["id"] for c in report["candidates"]])

    def test_pending_association_blocks(self):
        api = FakeAPI()
        api.items["D"]["status"]["id"] = "OPEN"
        report = run(api, "B", apply_id="R", summary="收尾")
        self.assertFalse(candidate(report, "R")["eligible"])
        self.assertIn("D-1", candidate(report, "R")["incompleteSerialNumbers"])
        self.assertEqual(report["operation"]["status"], "skipped")
        self.assert_no_writes(api)

    def test_leaf_cannot_be_closed(self):
        api = FakeAPI()
        report = run(api, "D", apply_id="D", summary="收尾")
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["operation"]["status"], "skipped")
        self.assert_no_writes(api)

    def test_apply_posts_readback_and_updates_status(self):
        api = FakeAPI()
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"], {
            "commentId": "comment-1", "status": "completed", "error": None
        })
        self.assertEqual(api.posts, [("R", "全部完成")])
        self.assertEqual(api.status_calls, [("R", "DONE")])
        self.assertEqual(api.items["R"]["status"]["id"], "DONE")
        self.assertEqual(api.comments_calls, 2)

    def test_exact_duplicate_comment_is_reused(self):
        api = FakeAPI()
        api.comment_values = [{"id": "existing", "content": "全部完成"}]
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"]["commentId"], "existing")
        self.assertEqual(api.posts, [])
        self.assertEqual(api.status_calls, [("R", "DONE")])

    def test_timeout_uses_readback_without_retry(self):
        api = FakeAPI()
        api.post_mode = "timeout"
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"]["status"], "completed")
        self.assertEqual(report["operation"]["commentId"], "comment-1")
        self.assertEqual(len(api.posts), 1)
        self.assertEqual(api.status_calls, [("R", "DONE")])

    def test_post_readback_failure_prevents_status_update(self):
        api = FakeAPI()
        api.comment_fail_at = 2
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"]["status"], "failed")
        self.assertEqual(api.status_calls, [])

    def test_permission_failure_returns_partial_operation(self):
        api = FakeAPI()
        api.status_error = RuntimeError("权限不足")
        report = run(api, "B", apply_id="R", summary="全部完成")
        operation = report["operation"]
        self.assertEqual(operation["status"], "partial")
        self.assertEqual(operation["commentId"], "comment-1")
        self.assertIn("权限不足", operation["error"])
        self.assertEqual(api.items["R"]["status"]["id"], "OPEN")

    def test_new_incomplete_item_before_apply_aborts_all_writes(self):
        api = FakeAPI()

        def change(item_id, count):
            if item_id == "B" and count == 2:
                api.items["B"]["status"]["id"] = "OPEN"

        api.on_get = change
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"]["status"], "aborted")
        self.assertIn("B-1", candidate(report, "R")["incompleteSerialNumbers"])
        self.assert_no_writes(api)

    def test_status_race_after_comment_aborts_status_update(self):
        api = FakeAPI()

        def race(item_id, count):
            if item_id == "R" and count == 3:
                api.items["R"]["status"]["id"] = "OTHER"

        api.on_get = race
        report = run(api, "B", apply_id="R", summary="全部完成")
        self.assertEqual(report["operation"]["status"], "aborted")
        self.assertEqual(report["operation"]["commentId"], "comment-1")
        self.assertEqual(api.status_calls, [])

    def test_new_child_after_comment_prevents_close(self):
        api = FakeAPI()
        def add_child(item_id, count):
            if item_id == "B" and count == 3:
                api.items["X"] = api.item("X", "X-1", "新增子项", "R", "OPEN")
                api.relations["R", "SUB"].append("X")
        api.on_get = add_child
        report = run(api, "B", apply_id="R", summary="收尾")
        self.assertEqual(report["operation"]["status"], "aborted")
        self.assertEqual(report["operation"]["commentId"], "comment-1")
        self.assertIn("X-1", candidate(report, "R")["incompleteSerialNumbers"])
        self.assertEqual(api.status_calls, [])

    def test_other_sprint_dependency_is_distinct_from_children(self):
        api = FakeAPI()
        api.items["X"] = api.item("X", "X-1", "另一迭代依赖", None)
        api.items["X"]["sprint"] = {"id": "another"}
        api.relations["R", "DEPEND_ON"] = ["X"]
        result = candidate(run(api, "B"), "R")
        self.assertEqual(result["childrenCompleted"], 1)
        self.assertEqual(result["incomplete"][0]["relations"], ["DEPEND_ON"])
        self.assertEqual(result["incomplete"][0]["sprintId"], "another")
        self.assertFalse(result["eligible"])

    def test_completed_candidate_is_not_transitioned_again(self):
        api = FakeAPI()
        api.items["R"]["status"]["id"] = "DONE"
        report = run(api, "B", apply_id="R", summary="重复收尾")
        self.assertFalse(candidate(report, "R")["eligible"])
        self.assertEqual(report["operation"]["status"], "skipped")
        self.assert_no_writes(api)

    def test_unknown_workflow_forbids_apply(self):
        api = FakeAPI()
        api.items["R"]["workitemType"]["id"] = "unknown"
        report = run(api, "B", apply_id="R", summary="收尾")
        self.assertFalse(report["ok"])
        self.assertTrue(candidate(report, "R")["unknown"])
        self.assert_no_writes(api)

    def test_parent_cycle_missing_path_and_multiple_parents(self):
        cases = []
        cycle = FakeAPI()
        cycle.items["T"]["parentId"] = "R"
        cycle.relations[("T", "PARENT")] = ["R"]
        cycle.relations[("R", "SUB")] = ["B", "T"]
        cases.append((cycle, "循环"))

        missing = FakeAPI()
        missing.relations[("T", "SUB")] = []
        cases.append((missing, "漏掉路径子项"))

        multiple = FakeAPI()
        multiple.relations[("R", "PARENT")] = ["D"]
        cases.append((multiple, "多父冲突"))

        for api, message in cases:
            with self.subTest(message=message):
                report = run(api, "B", apply_id="R", summary="收尾")
                self.assertFalse(report["ok"])
                self.assertIn(message, report["errors"][0]["reason"])
                self.assert_no_writes(api)

    def test_incomplete_item_data_forbids_apply(self):
        api = FakeAPI()
        del api.items["B"]["status"]
        report = run(api, "B", apply_id="R", summary="收尾")
        self.assertFalse(report["ok"])
        self.assertEqual(report["operation"]["status"], "skipped")
        self.assert_no_writes(api)

    def test_nonempty_summary_is_required(self):
        api = FakeAPI()
        report = run(api, "B", apply_id="R", summary="  ")
        self.assertEqual(report["operation"]["status"], "skipped")
        self.assert_no_writes(api)


if __name__ == "__main__":
    unittest.main()

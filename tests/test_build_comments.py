import threading
import unittest
from types import SimpleNamespace

from yunxiao_core.build_comments import collect, index_items


def comment(comment_id, content, created="2024-05-01 10:00:00"):
    return {"id": comment_id, "gmtCreate": created, "content": content}


def target(application, branch):
    return SimpleNamespace(application=application, branch=branch)


class CollectTests(unittest.TestCase):
    def test_empty_scope(self):
        builds, warnings, coverage = collect([], [target("web", "test_1")], lambda _: [])
        self.assertEqual(builds, [])
        self.assertEqual(warnings, [])
        self.assertEqual(coverage, {"complete": True, "requestedIds": [], "failedIds": []})

    def test_duplicate_ids_are_deduped(self):
        calls = []

        def read_comments(item_id):
            calls.append(item_id)
            return [comment(1, "测试环境构建 | web | test_1 | UAT | 12")]

        items = [{"id": 7, "number": "test_1"}, {"id": 7, "number": "test_1"}]
        builds, warnings, coverage = collect(items, [target("web", "test_1")], read_comments)
        self.assertEqual(calls, [7])
        self.assertEqual(len(builds), 1)
        self.assertEqual(warnings, [])
        self.assertEqual(coverage, {"complete": True, "requestedIds": [7], "failedIds": []})

    def test_partial_failure_keeps_other_evidence(self):
        def read_comments(item_id):
            if item_id == 2:
                raise RuntimeError("接口超时")
            return [comment(10, "测试环境构建 | web | test_1 | UAT | 12")]

        items = [{"id": 1, "number": "test_1"}, {"id": 2, "number": "test_2"}]
        builds, warnings, coverage = collect(items, [target("web", "test_1")], read_comments)
        self.assertEqual([b["workItem"]["id"] for b in builds], [1])
        self.assertEqual(len(warnings), 1)
        self.assertIn("2", warnings[0])
        self.assertIn("接口超时", warnings[0])
        self.assertEqual(coverage, {"complete": False, "requestedIds": [1, 2], "failedIds": [2]})

    def test_item_without_number(self):
        item = {"id": 5}
        builds, warnings, coverage = collect(
            [item],
            [target("web", "test_1")],
            lambda _: [comment(3, "测试环境构建 | web | test_1 | UAT | 12")],
        )
        self.assertEqual(len(builds), 1)
        self.assertIs(builds[0]["workItem"], item)
        self.assertEqual(warnings, [])
        self.assertTrue(coverage["complete"])

    def test_interfering_branch_is_filtered(self):
        content = "\n".join(
            [
                "测试环境构建 | web | test_2 | UAT | 30",
                "测试环境构建 | web | test_1 | UAT | 12",
                "测试环境构建 | web | Test_1 | UAT | 40",
                "普通表格 | web | test_1 | UAT | 10",
                "测试环境构建 | api | test_1 | UAT | 50",
            ]
        )
        builds, warnings, coverage = collect(
            [{"id": 1}], [target("web", "test_1")], lambda _: [comment(9, content)]
        )
        self.assertEqual([b["buildNumber"] for b in builds], ["12"])
        self.assertEqual(warnings, [])
        self.assertTrue(coverage["complete"])

    def test_rich_text_parsing(self):
        content = (
            "<p>说明文字</p>"
            "<p>| 测试环境构建 | `WEB` | test_1 | UAT&nbsp;| 12 |</p>"
            "测试环境构建 | web | test_1 | UAT | 13<br>"
            "构建 | web | test_1 | UAT"
        )
        builds, warnings, _ = collect(
            [{"id": 1}], [target("web", "test_1")], lambda _: [comment(7, content)]
        )
        self.assertEqual([b["buildNumber"] for b in builds], ["12", "13"])
        self.assertEqual(builds[0]["application"], "WEB")
        self.assertEqual(builds[0]["environment"], "UAT")
        self.assertEqual(warnings, [])

    def test_record_fields(self):
        item = {"id": 9, "number": "test_1"}
        one = comment(4, "测试环境构建 | web | test_1 | UAT | 12", created="2024-06-01 09:30:00")
        builds, _, _ = collect([item], [target("web", "test_1")], lambda _: [one])
        self.assertEqual(
            builds,
            [
                {
                    "application": "web",
                    "branch": "test_1",
                    "environment": "UAT",
                    "buildNumber": "12",
                    "workItem": item,
                    "commentId": 4,
                    "recordedAt": "2024-06-01 09:30:00",
                    "source": "comment",
                }
            ],
        )

    def test_order_follows_items_and_comments(self):
        comments = {
            1: [
                comment(11, "测试环境构建 | web | test_1 | UAT | 1"),
                comment(12, "测试环境构建 | web | test_1 | UAT | 2"),
            ],
            2: [comment(21, "测试环境构建 | web | test_1 | UAT | 3")],
            3: [],
        }
        builds, _, coverage = collect(
            [{"id": 1}, {"id": 2}, {"id": 3}],
            [target("web", "test_1")],
            lambda item_id: comments[item_id],
        )
        self.assertEqual([b["buildNumber"] for b in builds], ["1", "2", "3"])
        self.assertEqual(coverage["requestedIds"], [1, 2, 3])

    def test_invalid_workers_rejected(self):
        with self.assertRaises(ValueError):
            collect([], [], lambda _: [], workers=0)

    def test_reads_run_concurrently_but_bounded(self):
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=5)
        stats = {"active": 0, "peak": 0}

        def read_comments(item_id):
            with lock:
                stats["active"] += 1
                stats["peak"] = max(stats["peak"], stats["active"])
            try:
                barrier.wait()
            finally:
                with lock:
                    stats["active"] -= 1
            return []

        items = [{"id": i} for i in range(4)]
        _, warnings, coverage = collect(items, [], read_comments, workers=2)
        self.assertTrue(coverage["complete"], warnings)
        self.assertEqual(stats["peak"], 2)


class IndexItemsTests(unittest.TestCase):
    def test_default_scope_and_by_number(self):
        rows = [
            {"id": 1, "number": "Test-1"},
            {"id": 1, "number": "Test-1"},
            {"id": 2, "number": "web-12"},
            {"id": 3},
        ]
        scoped, by_number, warnings = index_items(rows)
        self.assertEqual([r["id"] for r in scoped], [1, 2, 3])
        self.assertEqual(sorted(by_number), ["test-1", "web-12"])
        self.assertIs(by_number["test-1"], rows[0])
        self.assertEqual(warnings, [])

    def test_requested_selection_case_insensitive(self):
        rows = [
            {"id": 1, "number": "test-1"},
            {"id": 2, "number": "WEB-12"},
            {"id": 3, "number": "other"},
        ]
        scoped, by_number, warnings = index_items(rows, ["WEB-12", "test-1"])
        self.assertEqual([r["id"] for r in scoped], [1, 2])
        self.assertEqual(sorted(by_number), ["test-1", "web-12"])
        self.assertEqual(warnings, [])

    def test_requested_number_not_found(self):
        with self.assertRaises(ValueError):
            index_items([{"id": 1, "number": "test-1"}], ["missing"])

    def test_requested_number_ambiguous(self):
        rows = [{"id": 1, "number": "web"}, {"id": 2, "number": "WEB"}]
        with self.assertRaises(ValueError):
            index_items(rows, ["web"])

    def test_ambiguous_number_skips_git_attribution(self):
        rows = [
            {"id": 1, "number": "web"},
            {"id": 2, "number": "Web"},
            {"id": 3, "number": "test-1"},
        ]
        scoped, by_number, warnings = index_items(rows)
        self.assertEqual([r["id"] for r in scoped], [1, 2, 3])
        self.assertNotIn("web", by_number)
        self.assertIs(by_number["test-1"], rows[2])
        self.assertEqual(len(warnings), 1)
        self.assertIn("web", warnings[0])

    def test_invalid_numbers_are_not_indexed(self):
        rows = [
            {"id": 1, "number": "1web"},
            {"id": 2, "number": "web-1-2"},
            {"id": 3, "number": "web-12"},
            {"id": 4, "number": "web_"},
        ]
        scoped, by_number, warnings = index_items(rows)
        self.assertEqual([r["id"] for r in scoped], [1, 2, 3, 4])
        self.assertEqual(sorted(by_number), ["web-12"])
        self.assertEqual(warnings, [])

    def test_requested_invalid_number_selected_but_not_indexed(self):
        rows = [{"id": 1, "number": "12x"}, {"id": 2, "number": "ok_1"}]
        scoped, by_number, warnings = index_items(rows, ["12x"])
        self.assertEqual([r["id"] for r in scoped], [1])
        self.assertEqual(by_number, {})
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()

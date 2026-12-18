import unittest

from yunxiao_core.graph import ASSOCIATED, SUB, Graph


def item(iid, category, parent=None):
    return {"id": iid, "categoryId": category, "parentId": parent}


def rec(rid, target, rtype=None):
    record = {"id": rid, "resourceId": target}
    if rtype is not None:
        record["resourceType"] = rtype
    return record


def ids(items):
    return [entry["id"] for entry in items]


def basic_fixture():
    items = [item("R", "Req"), item("T", "Task", "R"), item("B", "Bug")]
    relations = {
        "R": {SUB: [rec("s1", "T", "Task")]},
        "T": {ASSOCIATED: [rec("a1", "B", "Bug")]},
    }
    return items, relations


class FakeGraph(Graph):
    """合成子类：实现 get_item / records 两个回调。

    items: 事项列表；relations: {owner: {关系类型: [记录]}}；
    forbidden: 读取关系时抛 RuntimeError（模拟无权限）的 owner。
    """

    def __init__(self, items=(), relations=None, forbidden=()):
        super().__init__(organization_id="org-test")
        self.items = {str(raw["id"]): dict(raw) for raw in items}
        self.relations = {
            str(owner): {str(kind): list(recs) for kind, recs in by_type.items()}
            for owner, by_type in (relations or {}).items()
        }
        self.forbidden = {str(x) for x in forbidden}
        self.item_reads = []
        self.record_reads = []

    def get_item(self, ref):
        ref = str(ref)
        self.item_reads.append(ref)
        if ref not in self.items:
            raise RuntimeError(f"事项不存在: {ref}")
        return self.items[ref]

    def records(self, owner_id, relation_type):
        owner = str(owner_id)
        self.record_reads.append((owner, str(relation_type)))
        if owner in self.forbidden:
            raise RuntimeError(f"无权限读取 {owner} 的 {relation_type} 关系")
        return self.relations.get(owner, {}).get(str(relation_type), [])


class CallbackTests(unittest.TestCase):
    def test_initial_state(self):
        graph = Graph()
        self.assertIsNone(graph.organization_id)
        self.assertEqual(graph.cache, {})
        self.assertEqual(graph.unavailable, set())
        self.assertEqual(graph.edges, {})
        self.assertEqual(graph.warnings, [])
        self.assertEqual(graph.ignored, [])
        self.assertTrue(graph.complete)

    def test_default_callbacks_raise(self):
        graph = Graph(organization_id="org-1")
        self.assertEqual(graph.organization_id, "org-1")
        with self.assertRaises(RuntimeError):
            graph.get_item("X")
        with self.assertRaises(RuntimeError):
            graph.records("X", SUB)

    def test_get_related_item_marks_unavailable(self):
        graph = Graph()
        self.assertIsNone(graph.get_related_item("404"))
        self.assertEqual(graph.unavailable, {"404"})
        self.assertFalse(graph.complete)
        self.assertEqual(len(graph.warnings), 1)
        self.assertIn("404", graph.warnings[0])
        self.assertIsNone(graph.get_related_item("404"))  # 失败结果已缓存
        self.assertEqual(len(graph.warnings), 1)          # 不重复告警

    def test_get_related_item_invalid_payload(self):
        graph = Graph()
        graph.get_item = lambda ref: {"categoryId": "Task"}  # 外部注入：缺少 id
        self.assertIsNone(graph.get_related_item("X"))
        self.assertEqual(graph.unavailable, {"X"})
        self.assertFalse(graph.complete)

    def test_relation_ids_records_failure(self):
        graph = Graph()
        self.assertEqual(graph.relation_ids("T", SUB), [])
        self.assertFalse(graph.complete)
        self.assertTrue(any("SUB" in w for w in graph.warnings))

    def test_connect_dedups_and_normalizes_ids(self):
        graph = Graph()
        graph.connect("R", "T", SUB)
        graph.connect("R", "T", SUB)
        graph.connect(1, 2, ASSOCIATED)
        self.assertEqual(graph.edges, {
            ("R", "T", SUB): {"from": "R", "to": "T", "type": SUB},
            ("1", "2", ASSOCIATED): {"from": "1", "to": "2", "type": ASSOCIATED},
        })


class RelationIdsTests(unittest.TestCase):
    def test_filter_types_dedup_and_order(self):
        records = [
            rec("r1", "B", "Bug"),
            rec("r2", "B", "BUG"),               # 重复对象：去重
            rec("r3", "C", "task"),              # 大小写无关
            rec("r4", "D", "WORKITEM"),
            rec("r5", "E"),                      # 类型缺省：允许
            rec("w1", "W", "Wiki"),              # 非工作项 -> ignored
            rec("w2", "D2", "document"),
            rec("w3", "C3", "COMMIT"),
            rec("u1", "P", "Pipeline"),          # 未知类型 -> 警告
            {"id": "u2", "resourceType": "Task"},  # 缺 resourceId -> 警告
        ]
        graph = FakeGraph(relations={"T": {ASSOCIATED: records}})
        self.assertEqual(graph.relation_ids("T", ASSOCIATED), ["B", "C", "D", "E"])
        self.assertEqual(len(graph.ignored), 3)
        self.assertTrue(all("非工作项" in s for s in graph.ignored))
        self.assertTrue(any("W" in s for s in graph.ignored))
        self.assertEqual(len(graph.warnings), 2)
        self.assertTrue(any("Pipeline" in w for w in graph.warnings))
        self.assertTrue(any("u2" in w for w in graph.warnings))
        self.assertFalse(graph.complete)


class ReadTests(unittest.TestCase):
    def test_forward_query(self):
        items, relations = basic_fixture()
        graph = FakeGraph(items, relations)
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T", "B"]))  # 锚点在首位
        self.assertTrue(graph.complete)
        self.assertEqual(graph.warnings, [])
        self.assertEqual(graph.edges, {
            ("R", "T", SUB): {"from": "R", "to": "T", "type": SUB},
            ("T", "B", ASSOCIATED): {"from": "T", "to": "B", "type": ASSOCIATED},
        })
        # 事项与关系都没有重复读取
        self.assertEqual(len(graph.item_reads), len(set(graph.item_reads)))
        self.assertEqual(len(graph.record_reads), len(set(graph.record_reads)))

    def test_reverse_query_on_same_instance(self):
        items, relations = basic_fixture()
        relations["B"] = {ASSOCIATED: [rec("a2", "T", "Task")]}  # 反向也可见
        graph = FakeGraph(items, relations)
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T", "B"]))
        anchor, result = graph.read(item("B", "Bug"))  # 反查：B 无父，自身即锚点
        self.assertEqual((anchor, ids(result)), ("B", ["B", "T"]))
        self.assertEqual(set(graph.edges), {
            ("R", "T", SUB), ("T", "B", ASSOCIATED), ("B", "T", ASSOCIATED),
        })
        self.assertTrue(graph.complete)

    def test_multilayer_and_rediscovered_edges_are_not_cycles(self):
        graph = FakeGraph(
            [
                item("R", "Req"),
                item("T0", "Task", "R"),
                item("T1", "Task", "R"),
                item("T2", "Task", "T1"),
            ],
            {
                "R": {SUB: [rec("s1", "T0", "Task"), rec("s2", "T1", "Task")]},
                "T1": {SUB: [rec("s3", "T2", "Task")]},
            },
        )
        anchor, result = graph.read(item("T2", "Task", "T1"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T1", "T2", "T0"]))
        self.assertTrue(graph.complete)
        self.assertEqual(graph.warnings, [])  # 重复发现的同一条边没有被误判为环
        self.assertEqual(set(graph.edges), {
            ("R", "T0", SUB), ("R", "T1", SUB), ("T1", "T2", SUB),
        })

    def test_selected_requirement_is_anchor_without_walking_up(self):
        graph = FakeGraph(
            [item("R", "Req", "R2"), item("R2", "Req"), item("B", "Bug")],
            {"R": {ASSOCIATED: [rec("a1", "B", "Bug")]}},
        )
        anchor, result = graph.read(item("R", "Req", "R2"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "B"]))
        self.assertNotIn("R2", graph.cache)  # 遇到 Req 即停，不再上溯
        self.assertEqual(set(graph.edges), {("R", "B", ASSOCIATED)})

    def test_association_descendants_and_no_assoc_recursion(self):
        graph = FakeGraph(
            [
                item("R", "Req"),
                item("T", "Task", "R"),
                item("B", "Bug"),
                item("B1", "Bug", "B"),
                item("X", "Task"),
            ],
            {
                "R": {SUB: [rec("s1", "T", "Task")]},
                "T": {ASSOCIATED: [rec("a1", "B", "Bug")]},
                "B": {SUB: [rec("s2", "B1", "Bug")], ASSOCIATED: [rec("a2", "X", "Task")]},
            },
        )
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T", "B", "B1"]))
        self.assertNotIn("X", ids(result))   # 不递归查关联的关联
        self.assertNotIn("X", graph.cache)
        self.assertEqual(set(graph.edges), {
            ("R", "T", SUB), ("T", "B", ASSOCIATED), ("B", "B1", SUB),
        })
        self.assertTrue(graph.complete)

    def test_unknown_parent(self):
        graph = FakeGraph([item("T", "Task", "R404")])
        anchor, result = graph.read(item("T", "Task", "R404"))
        self.assertEqual((anchor, ids(result)), ("T", ["T"]))
        self.assertEqual(graph.unavailable, {"R404"})
        self.assertFalse(graph.complete)
        self.assertTrue(any("R404" in w for w in graph.warnings))

    def test_unknown_association_target(self):
        graph = FakeGraph(
            [item("R", "Req"), item("T", "Task", "R")],
            {
                "R": {SUB: [rec("s1", "T", "Task")]},
                "T": {ASSOCIATED: [rec("a1", "B404", "Bug")]},
            },
        )
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T"]))
        self.assertEqual(graph.unavailable, {"B404"})
        self.assertFalse(graph.complete)

    def test_permission_error_returns_partial_result(self):
        graph = FakeGraph(
            [item("R", "Req"), item("T", "Task", "R")],
            {"R": {SUB: [rec("s1", "T", "Task")]}},
            forbidden=["R"],
        )
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T"]))  # 上溯不受影响
        self.assertFalse(graph.complete)
        self.assertEqual(len(graph.warnings), 2)  # R 的 ASSOCIATED 与 SUB 读取失败
        self.assertTrue(any("无权限" in w for w in graph.warnings))
        self.assertIn(("R", "T", SUB), graph.edges)

    def test_no_association(self):
        graph = FakeGraph(
            [item("R", "Req"), item("T", "Task", "R")],
            {"R": {SUB: [rec("s1", "T", "Task")]}},
        )
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T"]))
        self.assertEqual(graph.ignored, [])
        self.assertEqual(graph.warnings, [])
        self.assertTrue(graph.complete)
        self.assertEqual(set(graph.edges), {("R", "T", SUB)})

    def test_parent_cycle_detected(self):
        graph = FakeGraph([item("A", "Task", "B"), item("B", "Task", "A")])
        anchor, result = graph.read(item("A", "Task", "B"))
        self.assertEqual((anchor, ids(result)), ("B", ["B", "A"]))
        self.assertFalse(graph.complete)
        self.assertTrue(any("父环" in w for w in graph.warnings))
        self.assertEqual(set(graph.edges), {("B", "A", SUB)})

    def test_child_cycle_detected_without_infinite_loop(self):
        graph = FakeGraph(
            [item("R", "Req"), item("A", "Task", "R")],
            {
                "R": {SUB: [rec("s1", "A", "Task")]},
                "A": {SUB: [rec("s2", "R", "Req")]},
            },
        )
        anchor, result = graph.read(item("A", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "A"]))
        self.assertEqual(len(result), 2)  # 无死循环、无重复读取
        self.assertFalse(graph.complete)
        self.assertTrue(any("子环" in w for w in graph.warnings))
        self.assertEqual(set(graph.edges), {("R", "A", SUB), ("A", "R", SUB)})

    def test_conflicting_parents_detected(self):
        graph = FakeGraph(
            [
                item("R", "Req"),
                item("T1", "Task", "R"),
                item("T2", "Task", "R"),
                item("G", "Task", "T1"),
            ],
            {
                "R": {SUB: [rec("s1", "T1", "Task"), rec("s2", "T2", "Task")]},
                "T1": {SUB: [rec("s3", "G", "Task")]},
                "T2": {SUB: [rec("s4", "G", "Task")]},
            },
        )
        anchor, result = graph.read(item("T2", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T2", "T1", "G"]))
        self.assertFalse(graph.complete)
        self.assertTrue(any("冲突父节点" in w for w in graph.warnings))

    def test_mixed_types(self):
        assoc = [
            rec("a1", "B", "Bug"),          # 正常关联
            rec("a2", "W1", "Wiki"),        # 非工作项 -> ignored
            rec("a3", "P1", "Pipeline"),    # 未知类型 -> 警告
            {"id": "a4", "resourceType": "Task"},  # 缺 ID -> 警告
        ]
        graph = FakeGraph(
            [item("R", "Req"), item("T", "Task", "R"), item("B", "Bug", "R")],
            {
                "R": {SUB: [rec("s1", "T", "Task"), rec("s2", "B", "Bug")]},
                "T": {ASSOCIATED: assoc},
            },
        )
        anchor, result = graph.read(item("T", "Task", "R"))
        self.assertEqual((anchor, ids(result)), ("R", ["R", "T", "B"]))
        self.assertEqual(len(graph.ignored), 1)
        self.assertIn("W1", graph.ignored[0])
        self.assertFalse(graph.complete)
        self.assertEqual(len(graph.warnings), 2)
        self.assertTrue(any("Pipeline" in w for w in graph.warnings))
        self.assertTrue(any("a4" in w for w in graph.warnings))
        self.assertEqual(set(graph.edges), {
            ("R", "T", SUB), ("R", "B", SUB), ("T", "B", ASSOCIATED),
        })

    def test_integer_ids_are_normalized_to_strings(self):
        graph = FakeGraph(
            [item(1, "Req"), item(2, "Task", 1)],
            {
                1: {SUB: [{"id": "s", "resourceId": 2, "resourceType": "Task"}]},
                2: {ASSOCIATED: [{"id": "a", "resourceId": 1, "resourceType": "Req"}]},
            },
        )
        anchor, result = graph.read(item(2, "Task", 1))
        self.assertEqual(anchor, "1")
        self.assertEqual(ids(result), ["1", "2"])
        self.assertTrue(all(isinstance(entry["id"], str) for entry in result))
        self.assertIn(("1", "2", SUB), graph.edges)
        self.assertIn(("2", "1", ASSOCIATED), graph.edges)
        self.assertTrue(graph.complete)

    def test_invalid_selected(self):
        graph = FakeGraph()
        self.assertEqual(graph.read({}), (None, []))
        self.assertFalse(graph.complete)
        self.assertEqual(len(graph.warnings), 1)

    def test_deep_chain_avoids_recursion_overflow(self):
        depth = 1500  # 超过默认递归上限，验证上溯/广度优先全程迭代
        items = [item("R", "Req")] + [
            item(f"T{i}", "Task", "R" if i == 1 else f"T{i-1}")
            for i in range(1, depth)
        ]
        relations = {}
        for i in range(1, depth):
            owner = "R" if i == 1 else f"T{i-1}"
            relations[owner] = {SUB: [rec(f"s{i}", f"T{i}", "Task")]}
        graph = FakeGraph(items, relations)
        anchor, result = graph.read(item(f"T{depth-1}", "Task", f"T{depth-2}"))
        self.assertEqual(anchor, "R")
        self.assertEqual(ids(result), ["R"] + [f"T{i}" for i in range(1, depth)])
        self.assertTrue(graph.complete)
        self.assertEqual(graph.warnings, [])


if __name__ == "__main__":
    unittest.main()

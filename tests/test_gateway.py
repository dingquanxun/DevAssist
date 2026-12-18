from __future__ import annotations

import json
import math
import unittest
from typing import Any

from yunxiao_core.gateway import Base, Ledger


def _make_item(
    item_id: str = "WI-1",
    status_id: str = "st-open",
    estimate: Any = "3.5",
    actual: Any = "1.25h",
    rollup_est: Any = "10",
    rollup_act: Any = None,
) -> dict[str, Any]:
    fields: list[dict[str, Any]] = []
    if estimate is not None:
        fields.append({"fieldName": "预计工时", "values": [{"displayValue": estimate}]})
    if actual is not None:
        fields.append({"fieldName": "实际工时", "values": [{"identifier": actual}]})
    if rollup_est is not None:
        fields.append({"fieldName": "预计工时汇总", "values": [{"displayValue": rollup_est}]})
    if rollup_act is not None:
        fields.append({"fieldName": "实际工时汇总", "values": [{"displayValue": rollup_act}]})
    return {
        "id": item_id,
        "serialNumber": "SN-100",
        "space": {"id": "proj-1"},
        "workitemType": {"id": "type-task"},
        "status": {"id": status_id},
        "customFieldValues": fields,
    }


class TestBase(unittest.TestCase):
    def test_done_id_and_status_comments_post_url_related(self) -> None:
        calls: list[tuple[Any, ...]] = []
        item = _make_item()

        def api_call(op: str, *args: Any) -> Any:
            calls.append((op, *args))
            if op == "get-workitem-workflow":
                return {
                    "statuses": [
                        {"id": "st-open", "name": "进行中"},
                        {"id": "st-done", "displayName": "已完成"},
                    ]
                }
            if op == "list-workitem-comments":
                return [{"id": "c1", "content": "hi"}]
            return {"ok": True}

        base = Base(
            api_call=api_call,
            get_item=lambda iid: item,
            identity=lambda: "user-1",
            link=lambda it: f"https://example.test/{it['id']}",
            relations=lambda iid, kind: [f"{iid}-{kind}-2"],
        )
        self.assertEqual(base.get("WI-1")["serialNumber"], "SN-100")
        self.assertEqual(base.done_id(item), "st-done")
        base.set_status("WI-1", "st-done")
        self.assertEqual(base.url(item), "https://example.test/WI-1")
        self.assertEqual(len(base.comments("WI-1")), 1)
        base.post("WI-1", "完成验证")
        self.assertEqual(base.related("WI-1", "parent"), ["WI-1-parent-2"])

        self.assertIn(
            ("update-workitem", "--id", "WI-1", "--biz-body", json.dumps({"status": "st-done"})),
            calls,
        )
        self.assertIn(
            ("create-workitem-comment", "--id", "WI-1", "--format-type", "MARKDOWN", "--content", "完成验证"),
            calls,
        )

    def test_done_id_errors_and_missing_relations(self) -> None:
        item = _make_item(status_id="st-missing")

        def api_dup(op: str, *args: Any) -> Any:
            return {
                "statuses": [
                    {"id": "st-open", "name": "已完成"},
                    {"id": "st-done", "displayName": "已完成"},
                ]
            }

        base = Base(api_dup, lambda _: item, lambda: "u1", lambda _: "http://x")
        with self.assertRaises(RuntimeError):
            base.done_id(item)

        item_ok = _make_item(status_id="st-open")
        with self.assertRaises(RuntimeError):
            base.done_id(item_ok)
        with self.assertRaises(RuntimeError):
            base.related("WI-1", "child")


class TestLedger(unittest.TestCase):
    def _build_ledger(self, state: dict[str, Any], timeout_on_write: bool = False) -> tuple[Ledger, list[tuple[Any, ...]]]:
        calls: list[tuple[Any, ...]] = []

        def api_call(op: str, *args: Any) -> Any:
            calls.append((op, *args))
            if op == "list-effort-records":
                return [{"id": "ef-1", "actualTime": 2}]
            if op == "get-workitem-type-field-config":
                return [
                    {"id": "f-readonly", "name": "预计工时", "format": "NUMBER", "readOnly": True},
                    {"id": "f-est", "name": "预计工时", "format": "DOUBLE"},
                ]
            if op == "update-workitem":
                payload = json.loads(args[args.index("--biz-body") + 1])
                state["item"] = _make_item(estimate=payload["f-est"])
                if timeout_on_write:
                    raise TimeoutError("写入超时")
                return {"ok": True}
            return {"ok": True}

        ledger = Ledger(
            api_call=api_call,
            get_item=lambda iid: state["item"],
            identity=lambda: "user-42",
            link=lambda it: f"https://example.test/{it['id']}",
        )
        return ledger, calls

    def test_get_records_me_add(self) -> None:
        state = {"item": _make_item()}
        ledger, calls = self._build_ledger(state)
        item = ledger.get("WI-1")
        self.assertEqual(item["estimate"], "3.5")
        self.assertEqual(item["actual"], "1.25")
        self.assertEqual(float(item["rollupEstimate"]), 10.0)
        self.assertIsNone(item["rollupActual"])
        self.assertEqual(ledger.me(), "user-42")
        self.assertEqual(len(ledger.records("WI-1")), 1)
        ledger.add("WI-1", 2.5, "2026-05-01", "接口联调")
        self.assertIn(
            (
                "create-effort-record",
                "--id", "WI-1",
                "--gmt-start", "2026-05-01",
                "--gmt-end", "2026-05-01",
                "--actual-time", "2.5",
                "--description", "接口联调",
            ),
            calls,
        )

    def test_update_plan_preview_skip_apply_and_timeout_verify(self) -> None:
        state = {"item": _make_item(estimate="4")}
        ledger, calls = self._build_ledger(state)

        skipped = ledger.update_plan("WI-1", 4, apply=True)
        self.assertEqual(skipped["status"], "skipped")
        self.assertTrue(skipped["verified"])

        preview = ledger.update_plan("WI-1", 6.5, apply=False)
        self.assertEqual(preview["status"], "preview")
        self.assertFalse(preview["applied"])
        self.assertFalse(any(c[0] == "update-workitem" for c in calls))

        updated = ledger.update_plan("WI-1", 6.5, apply=True)
        self.assertEqual(updated["status"], "updated")
        self.assertTrue(updated["verified"])
        self.assertEqual(updated["after"], "6.5")

        ledger_timeout, _ = self._build_ledger(state, timeout_on_write=True)
        res = ledger_timeout.update_plan("WI-1", 8, apply=True)
        self.assertEqual(res["status"], "updated")
        self.assertTrue(res["verified"])
        self.assertEqual(res["writeError"], "写入超时")

        for bad in (-1, math.nan, math.inf, True):
            with self.assertRaises(RuntimeError):
                ledger.update_plan("WI-1", bad, apply=False)


if __name__ == "__main__":
    unittest.main()

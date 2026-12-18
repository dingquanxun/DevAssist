import unittest
from types import SimpleNamespace

from yunxiao_core.assignment import reference_only, render_task


def _make_item(**overrides):
    item = {
        "id": "wi-100",
        "serialNumber": "PROJ-100",
        "subject": "实现订单导出接口",
        "description": "支持按时间范围导出订单 CSV。",
        "formatType": "MARKDOWN",
        "logicalStatus": "NORMAL",
        "status": {"name": "开发中", "displayName": "开发中", "nameEn": "IN_PROGRESS"},
        "parentId": None,
    }
    item.update(overrides)
    return item


def _make_sprint(**overrides):
    sprint = {"id": "sp-1", "name": "Sprint 24", "status": "ACTIVE"}
    sprint.update(overrides)
    return sprint


def _make_target(**overrides):
    data = {
        "application": "order-service",
        "repository_url": "https://git.example.com/org/order-service",
        "branch": "feature/proj-100",
        "branch_url": "https://git.example.com/org/order-service/tree/feature/proj-100",
    }
    data.update(overrides)
    return SimpleNamespace(**data)


class AssignmentTest(unittest.TestCase):
    def test_empty_rich_text_description_is_detected_as_missing(self):
        item = _make_item(
            formatType="RICHTEXT",
            description="<div><br></div><p>&nbsp;\u200b\u200c\ufeff</p>",
        )
        output = render_task(
            item,
            "https://pm.example.com/wi/PROJ-100",
            _make_sprint(),
            [_make_target()],
            permissions=("develop",),
        )
        self.assertIn("缺少有效说明", output)
        self.assertNotIn("<div>", output)
        self.assertNotIn("\u200b", output)

    def test_archived_and_completed_mask_permissions(self):
        cases = [
            (_make_item(status={"name": "已完成", "displayName": "已完成", "nameEn": "DONE"}), _make_sprint()),
            (_make_item(status={"name": "已关闭", "displayName": "已关闭", "nameEn": "CLOSED"}), _make_sprint()),
            (_make_item(logicalStatus="ARCHIVED"), _make_sprint()),
            (_make_item(), _make_sprint(status="ARCHIVED")),
            (_make_item(), None),
            (_make_item(), _make_sprint()),
        ]
        for idx, (item, sprint) in enumerate(cases):
            perms = () if idx == len(cases) - 1 else ("develop", "test", "merge")
            self.assertTrue(reference_only(item, sprint, perms), f"case {idx} should be reference_only")
            output = render_task(
                item,
                "https://pm.example.com/wi/PROJ-100",
                sprint,
                [_make_target()],
                permissions=perms,
            )
            self.assertIn("仅参考（不执行交付指令）", output)
            self.assertNotIn("## 交付要求", output)
            self.assertNotIn("### 开发要求", output)
            self.assertNotIn("### 自测要求", output)
            self.assertNotIn("### 合入要求", output)

    def test_develop_only_permission(self):
        item = _make_item()
        sprint = _make_sprint()
        self.assertFalse(reference_only(item, sprint, ("develop",)))
        output = render_task(
            item,
            "https://pm.example.com/wi/PROJ-100",
            sprint,
            [_make_target()],
            permissions=("develop",),
        )
        self.assertIn("### 开发要求", output)
        self.assertNotIn("### 自测要求", output)
        self.assertNotIn("### 合入要求", output)

    def test_test_only_permission(self):
        item = _make_item()
        sprint = _make_sprint()
        self.assertFalse(reference_only(item, sprint, ("test",)))
        output = render_task(
            item,
            "https://pm.example.com/wi/PROJ-100",
            sprint,
            [_make_target()],
            permissions=("test",),
        )
        self.assertIn("### 自测要求", output)
        self.assertNotIn("### 开发要求", output)
        self.assertNotIn("### 合入要求", output)

    def test_explicit_merge_lists_app_branch_and_evidence(self):
        target = _make_target(
            application="billing-api",
            branch="release/2026-q4",
            branch_url="https://git.example.com/org/billing-api/tree/release/2026-q4",
        )
        output = render_task(
            _make_item(),
            "https://pm.example.com/wi/PROJ-100",
            _make_sprint(),
            [target],
            permissions=("merge",),
        )
        self.assertIn("### 合入要求", output)
        self.assertIn("`billing-api`", output)
        self.assertIn("`release/2026-q4`", output)
        self.assertIn("核验证据", output)
        self.assertNotIn("### 开发要求", output)
        self.assertNotIn("### 自测要求", output)

    def test_parent_extraction_quoting_and_warnings(self):
        parent = _make_item(
            id="wi-10",
            serialNumber="PROJ-10",
            subject="订单中心重构",
            formatType="RICHTEXT",
            description=(
                '<div><h2>验收条件</h2><p>1. 导出耗时小于 3 秒</p><p>2. 字段与账单一致</p></div>'
                '<div>参考 <a href="https://docs.example.com/api/order">订单联调文档</a></div>'
                '<div>Markdown 链接：[支付接口文档](https://docs.example.com/api/pay)</div>'
            ),
        )
        child = _make_item(
            parentId="wi-10",
            description="子项说明第一行\n子项说明第二行",
        )
        output = render_task(
            child,
            "https://pm.example.com/wi/PROJ-100",
            _make_sprint(),
            [_make_target()],
            parent=parent,
            parent_url="https://pm.example.com/wi/PROJ-10",
            permissions=("develop",),
            warnings=("部分自定义字段未同步",),
        )
        self.assertIn("[PROJ-10](https://pm.example.com/wi/PROJ-10)", output)
        self.assertIn("来自父项", output)
        self.assertIn("核对", output)
        self.assertIn("切勿将父项所有任务都分派给当前子项", output)
        self.assertIn("> 1. 导出耗时小于 3 秒", output)
        self.assertIn("[订单联调文档](https://docs.example.com/api/order)", output)
        self.assertIn("[支付接口文档](https://docs.example.com/api/pay)", output)
        self.assertIn("> 子项说明第一行", output)
        self.assertIn("> 实现订单导出接口", output)
        self.assertIn("部分自定义字段未同步", output)

    def test_unreadable_parent_generates_warning(self):
        child = _make_item(parentId="wi-999")
        output = render_task(
            child,
            "https://pm.example.com/wi/PROJ-100",
            _make_sprint(),
            [_make_target()],
            parent=None,
            parent_url="https://pm.example.com/wi/PROJ-999",
            permissions=(),
        )
        self.assertIn("## 警告", output)
        self.assertIn("未能读取直接父工作项", output)
        self.assertIn("[wi-999](https://pm.example.com/wi/PROJ-999)", output)


if __name__ == "__main__":
    unittest.main()

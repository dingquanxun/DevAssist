from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from typing import Any, Callable, Optional

from .workitem_context import display_field, hours

_PLAN_FIELDS = (
    ("预计工时", "estimate"),
    ("实际工时", "actual"),
    ("预计工时汇总", "rollupEstimate"),
    ("实际工时汇总", "rollupActual"),
)
_NUMERIC_FORMATS = {"NUMBER", "FLOAT", "DOUBLE", "DECIMAL", "INT", "INTEGER"}


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"{label}必须为非空字符串")
    return value.strip()


def _require_nested_id(item: dict[str, Any], key: str, label: str) -> str:
    node = item.get(key)
    if not isinstance(node, dict):
        raise RuntimeError(f"事项缺少有效{label}")
    return _require_str(node.get("id"), label)


def _format_hours(value, label="工时", allow_zero=True):
    try:
        num = Decimal(str(value))
    except (ValueError, InvalidOperation):
        raise RuntimeError(f"{label}需为有效小时数") from None
    if not num.is_finite() or num < 0 or (not allow_zero and num == 0):
        raise RuntimeError(f"{label}不能为负数或无效值")
    return str(num)


def _extract_custom_field(item, name):
    for value in display_field(item, name):
        parsed = hours(value)
        if parsed is None:
            raise RuntimeError(f"{name}字段格式无效")
        return str(parsed)
    return None


class Base:
    def __init__(
        self,
        api_call: Callable[..., Any],
        get_item: Callable[[str], dict[str, Any]],
        identity: Callable[[], str],
        link: Callable[[dict[str, Any]], str],
        done_name: str = "已完成",
        relations: Optional[Callable[[str, str], list[str]]] = None,
    ) -> None:
        self._api_call = api_call
        self._get_item = get_item
        self._identity = identity
        self._link = link
        self._done_name = _require_str(done_name, "完成状态名")
        self._relations = relations

    def get(self, item_id: str) -> dict[str, Any]:
        item = self._get_item(_require_str(item_id, "事项ID"))
        if not isinstance(item, dict):
            raise RuntimeError("事项数据必须为字典")
        return item

    def done_id(self, item: dict[str, Any]) -> str:
        project_id = _require_nested_id(item, "space", "项目ID")
        type_id = _require_nested_id(item, "workitemType", "工作项类型ID")
        current_id = _require_nested_id(item, "status", "当前状态ID")
        workflow = self._api_call(
            "get-workitem-workflow", "--project-id", project_id, "--id", type_id
        )
        statuses = workflow.get("statuses") if isinstance(workflow, dict) else None
        if not isinstance(statuses, list):
            raise RuntimeError("工作流缺少有效 statuses 列表")
        if not any(isinstance(s, dict) and s.get("id") == current_id for s in statuses):
            raise RuntimeError(f"当前状态 {current_id} 不存在于工作流中")
        matches = [
            s.get("id")
            for s in statuses
            if isinstance(s, dict)
            and (s.get("name") == self._done_name or s.get("displayName") == self._done_name)
        ]
        if len(matches) != 1 or not isinstance(matches[0], str) or not matches[0].strip():
            raise RuntimeError(f"完成状态 {self._done_name!r} 未唯一匹配")
        return matches[0]

    def set_status(self, item_id: str, target_id: str) -> Any:
        iid = _require_str(item_id, "事项ID")
        tid = _require_str(target_id, "目标状态ID")
        body = json.dumps({"status": tid}, ensure_ascii=False)
        return self._api_call("update-workitem", "--id", iid, "--biz-body", body)

    def url(self, item: dict[str, Any]) -> str:
        return _require_str(self._link(item), "事项链接")

    def comments(self, item_id: str) -> list[Any]:
        res = self._api_call("list-workitem-comments", "--id", _require_str(item_id, "事项ID"))
        if not isinstance(res, list):
            raise RuntimeError("评论列表返回格式错误")
        return res

    def post(self, item_id: str, text: str) -> Any:
        iid = _require_str(item_id, "事项ID")
        content = _require_str(text, "评论内容")
        return self._api_call(
            "create-workitem-comment", "--id", iid, "--format-type", "MARKDOWN", "--content", content
        )

    def related(self, item_id: str, kind: str) -> list[str]:
        if self._relations is None:
            raise RuntimeError("未配置关联查询函数")
        res = self._relations(_require_str(item_id, "事项ID"), _require_str(kind, "关联类型"))
        if not isinstance(res, list):
            raise RuntimeError("关联结果必须为列表")
        return res


class Ledger(Base):
    def get(self, item_id: str) -> dict[str, Any]:
        raw = super().get(item_id)
        enriched = dict(raw)
        for field_name, alias in _PLAN_FIELDS:
            enriched[alias] = _extract_custom_field(raw, field_name)
        return enriched

    def records(self, item_id: str) -> list[Any]:
        res = self._api_call("list-effort-records", "--id", _require_str(item_id, "事项ID"))
        if not isinstance(res, list) or any(
            not isinstance(row, dict) or row.get("workitemId", item_id) != item_id
            or not isinstance(row.get("owner") or {}, dict)
            or (row.get("id") is not None and not isinstance(row.get("id"), str))
            for row in res
        ):
            raise RuntimeError("工时记录返回格式或工作项归属错误")
        return res

    def me(self) -> str:
        return _require_str(self._identity(), "当前用户ID")

    def add(self, item_id: str, hours: str, date: str, description: str) -> Any:
        iid = _require_str(item_id, "事项ID")
        hours_str = _format_hours(hours, "实际工时", allow_zero=False)
        day = _require_str(date, "日期")
        desc = _require_str(description, "工时说明")
        response = self._api_call(
            "create-effort-record",
            "--id", iid,
            "--gmt-start", day,
            "--gmt-end", day,
            "--actual-time", hours_str,
            "--description", desc,
        )

        if isinstance(response, dict):
            return response.get("id")
        return response if isinstance(response, str) else None

    def _find_plan_field(self, project_id: str, type_id: str) -> dict[str, Any]:
        fields = self._api_call(
            "get-workitem-type-field-config", "--project-id", project_id, "--id", type_id
        )
        if not isinstance(fields, list):
            raise RuntimeError("字段配置返回格式错误")
        matches = [
            f
            for f in fields
            if isinstance(f, dict)
            and f.get("name") == "预计工时"
            and isinstance(f.get("id"), str)
            and f["id"].strip()
            and str(f.get("format", "")).upper() in _NUMERIC_FORMATS
            and not f.get("readOnly", False)
            and f.get("writable", True)
        ]
        if len(matches) != 1:
            raise RuntimeError("预计工时可写数字字段未唯一匹配")
        return matches[0]

    def update_plan(self, item_id: str, value: str, apply: bool = False) -> dict[str, Any]:
        iid = _require_str(item_id, "事项ID")
        target = _format_hours(value, "预计工时", allow_zero=True)
        steps: list[dict[str, Any]] = []
        item = self.get(iid)
        before = item["estimate"]
        steps.append({"step": "read", "ok": True, "estimate": before})
        project_id = _require_nested_id(item, "space", "项目ID")
        type_id = _require_nested_id(item, "workitemType", "工作项类型ID")
        field = self._find_plan_field(project_id, type_id)
        field_id = field["id"]
        steps.append({"step": "resolve_field", "ok": True, "fieldId": field_id})
        if str(field.get("format")).upper() in {"INT", "INTEGER"} and Decimal(target) % 1:
            raise RuntimeError("当前项目的预计工时只允许整数")
        if before is not None and Decimal(before) == Decimal(target):
            steps.append({"step": "skip", "ok": True, "reason": "当前值已满足目标"})
            return {
                "status": "skipped", "applied": False, "verified": True, "itemId": iid,
                "fieldId": field_id, "before": before, "target": target, "after": before,
                "steps": steps,
            }
        if not apply:
            steps.append({"step": "preview", "ok": True, "payload": {field_id: target}})
            return {
                "status": "preview", "applied": False, "verified": False, "itemId": iid,
                "fieldId": field_id, "before": before, "target": target, "after": before,
                "steps": steps,
            }
        current = self.get(iid)
        if (current["estimate"] != before or _require_nested_id(current, "space", "项目ID") != project_id
                or _require_nested_id(current, "workitemType", "工作项类型ID") != type_id):
            raise RuntimeError("写入前预计工时已变化，请重新核对")
        write_error: Optional[str] = None
        body = json.dumps({field_id: target}, ensure_ascii=False)
        try:
            self._api_call("update-workitem", "--id", iid, "--biz-body", body)
            steps.append({"step": "write", "ok": True, "payload": {field_id: target}})
        except (TimeoutError, RuntimeError) as exc:
            write_error = str(exc)
            steps.append({"step": "write", "ok": False, "error": write_error})
        try:
            after = self.get(iid)["estimate"]
        except RuntimeError as exc:
            return {"status": "pending_recheck", "applied": True, "verified": False, "itemId": iid,
                    "steps": steps, "error": str(exc)}
        verified = after is not None and Decimal(after) == Decimal(target)
        steps.append({"step": "verify", "ok": verified, "estimate": after})
        status = "updated" if verified else "failed"
        return {
            "status": status, "applied": True, "verified": verified, "itemId": iid,
            "fieldId": field_id, "before": before, "target": target, "after": after,
            "writeError": write_error, "steps": steps,
        }

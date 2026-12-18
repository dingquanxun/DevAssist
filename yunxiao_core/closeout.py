_POLICY_KINDS = {"ASSOCIATED", "DEPEND_ON", "DEPENDED_BY"}


class _Audit:
    def __init__(self, api):
        self.api = api
        self.items = {}
        self.relations = {}
        self.done_ids = {}

    def item(self, item_id):
        if not isinstance(item_id, str) or not item_id:
            raise RuntimeError("事项 ID 必须是非空字符串")
        if item_id in self.items:
            return self.items[item_id]
        item = self.api.get(item_id)
        if not isinstance(item, dict) or item.get("id") != item_id:
            raise RuntimeError(f"事项 {item_id} 数据不完整")
        for key in ("serialNumber", "subject", "categoryId"):
            if not isinstance(item.get(key), str):
                raise RuntimeError(f"事项 {item_id} 缺少有效字段 {key}")
        for key in ("space", "workitemType", "status"):
            value = item.get(key)
            if not isinstance(value, dict) or not isinstance(value.get("id"), str) or not value["id"].strip():
                raise RuntimeError(f"事项 {item_id} 缺少有效字段 {key}")
        if item.get("parentId") and not isinstance(item["parentId"], str):
            raise RuntimeError(f"事项 {item_id} 的 parentId 无效")
        self.items[item_id] = item
        return item

    def related(self, item_id, kind):
        key = (item_id, kind)
        if key not in self.relations:
            values = self.api.related(item_id, kind)
            if not isinstance(values, list) or any(
                not isinstance(value, str) or not value for value in values
            ):
                raise RuntimeError(f"事项 {item_id} 的 {kind} 关系数据不完整")
            self.relations[key] = sorted(set(values))
        return self.relations[key]

    def done_id(self, item):
        item_id = item["id"]
        if item_id not in self.done_ids:
            value = self.api.done_id(item)
            if not isinstance(value, str) or not value:
                raise RuntimeError(f"事项 {item_id} 的完成状态无效")
            self.done_ids[item_id] = value
        return self.done_ids[item_id]

    def url(self, item):
        value = self.api.url(item)
        if not isinstance(value, str):
            raise RuntimeError(f"事项 {item['id']} 的链接无效")
        return value


def _subtree(audit, root_id):
    ordered, seen, active = [], set(), {root_id}

    def walk(parent_id):
        for child_id in audit.related(parent_id, "SUB"):
            if child_id in active:
                raise RuntimeError(f"事项 {root_id} 的 SUB 关系存在循环")
            if child_id in seen:
                continue
            child = audit.item(child_id)
            if child.get("parentId") and child["parentId"] != parent_id:
                raise RuntimeError(f"事项 {child_id} 的直接父项与 SUB 不一致")
            seen.add(child_id)
            ordered.append(child_id)
            active.add(child_id)
            walk(child_id)
            active.remove(child_id)

    walk(root_id)
    return ordered


def _candidate(audit, item_id, ancestors, policies):
    item = audit.items[item_id]
    result = {
        "id": item_id,
        "serialNumber": item["serialNumber"],
        "projectId": item["space"]["id"],
        "workitemTypeId": item["workitemType"]["id"],
        "url": "",
        "status": item["status"]["id"],
        "doneStatus": None,
        "childCount": 0,
        "childrenCompleted": 0,
        "members": [],
        "total": 0,
        "completed": 0,
        "incompleteSerialNumbers": [],
        "incomplete": [],
        "unknown": [],
        "reasons": [],
        "eligible": False,
    }
    try:
        result["url"] = audit.url(item)
        done_id = audit.done_id(item)
        result["doneStatus"] = done_id
        entries = {}
        subtree = _subtree(audit, item_id)
        result["childCount"] = len(subtree)
        for child_id in subtree:
            entries[child_id] = {"item": audit.item(child_id), "kinds": ["SUB"]}
        for kind in policies:
            for related_id in audit.related(item_id, kind):
                if related_id == item_id or related_id in ancestors:
                    continue
                if related_id in entries:
                    entries[related_id]["kinds"].append(kind)
                else:
                    entries[related_id] = {
                        "item": audit.item(related_id), "kinds": [kind]
                    }
        result["total"] = len(entries)
        for related_id, entry in entries.items():
            related = entry["item"]
            status = related["status"]["id"]
            detail = {
                "id": related_id,
                "serialNumber": related["serialNumber"],
                "projectId": related["space"]["id"],
                "sprintId": (related.get("sprint") or {}).get("id"),
                "subject": related["subject"],
                "url": audit.url(related),
                "status": status,
                "relations": entry["kinds"],
            }
            detail["completed"] = status == audit.done_id(related)
            result["members"].append(detail)
            if detail["completed"]:
                result["completed"] += 1
                if "SUB" in entry["kinds"]:
                    result["childrenCompleted"] += 1
                continue
            result["incomplete"].append(detail)
            result["incompleteSerialNumbers"].append(related["serialNumber"])
        if not subtree:
            result["reasons"].append("没有 SUB 子项，禁止零子项收尾")
        if item["status"]["id"] == done_id:
            result["reasons"].append("候选已完成，禁止重复流转")
        if result["incomplete"]:
            result["reasons"].append("仍存在未完成事项")
        if str(item.get("logicalStatus", "")).lower() == "archived":
            result["reasons"].append("候选已归档")
        result["eligible"] = not result["reasons"]
    except (RuntimeError, RecursionError) as exc:
        result["unknown"].append({
            "scope": f"候选 {item_id} 的子树、关联或工作流",
            "reason": str(exc),
        })
        result["reasons"].append("预检数据不完整")
    return result


def _audit(api, selected_id, policies):
    audit = _Audit(api)
    report = {
        "selectedId": selected_id,
        "policies": list(policies),
        "candidates": [],
        "errors": [],
        "ok": False,
        "operation": None,
    }
    chain, seen = [], set()
    try:
        current_id = selected_id
        while True:
            if current_id in seen:
                raise RuntimeError(f"父子关系存在循环：{current_id}")
            seen.add(current_id)
            current = audit.item(current_id)
            chain.append(current_id)
            parents = audit.related(current_id, "PARENT")
            field_parent = current.get("parentId")
            if len(parents) > 1 or (
                field_parent and parents and parents != [field_parent]
            ):
                raise RuntimeError(f"事项 {current_id} 存在多父冲突")
            parent_id = field_parent or (parents[0] if parents else None)
            if parent_id is None:
                break
            audit.item(parent_id)
            if current_id not in audit.related(parent_id, "SUB"):
                raise RuntimeError(
                    f"父事项 {parent_id} 的 SUB 中漏掉路径子项 {current_id}"
                )
            current_id = parent_id
        candidate_ids = chain if audit.related(selected_id, "SUB") else chain[1:]
    except (RuntimeError, RecursionError) as exc:
        report["errors"].append({
            "scope": "选中项及祖先上溯路径",
            "reason": f"上溯或数据校验失败：{exc}",
        })
        candidate_ids = chain[1:]
    for candidate_id in candidate_ids:
        chain_index = chain.index(candidate_id)
        candidate = _candidate(
            audit, candidate_id, set(chain[chain_index + 1:]), policies
        )
        report["candidates"].append(candidate)
        report["errors"].extend(candidate["unknown"])
    if report["errors"]:
        for candidate in report["candidates"]:
            candidate["eligible"] = False
            if not candidate["unknown"]:
                candidate["reasons"].append("上溯路径或其他候选信息未查全")
    report["ok"] = not report["errors"]
    return report


def _operation(report, status, comment_id=None, error=None):
    report["operation"] = {
        "commentId": comment_id,
        "status": status,
        "error": error,
    }
    return report


def _reason(prefix, exc):
    return f"{prefix}：{str(exc) or exc.__class__.__name__}"


def _comments(api, item_id):
    values = api.comments(item_id)
    if not isinstance(values, list):
        raise RuntimeError("评论回读数据不完整")
    for value in values:
        if (
            not isinstance(value, dict)
            or not isinstance(value.get("id"), str) or not value["id"].strip()
            or not isinstance(value.get("content"), str)
        ):
            raise RuntimeError("评论回读数据不完整")
    return values


def _apply(api, report, candidate, summary):
    item_id = candidate["id"]
    posted = False
    try:
        matches = [
            value for value in _comments(api, item_id)
            if value["content"] == summary
        ]
    except (RuntimeError, ValueError, OSError) as exc:
        return _operation(report, "failed", error=_reason("评论读取失败", exc))
    if matches:
        ids = {value["id"] for value in matches}
        if len(ids) != 1:
            return _operation(report, "failed", error="重复评论无法确定唯一评论 ID")
        comment_id = ids.pop()
    else:
        post_error = None
        try:
            api.post(item_id, summary)
        except (RuntimeError, ValueError, OSError) as exc:
            post_error = exc
        try:
            matches = [
                value for value in _comments(api, item_id)
                if value["content"] == summary
            ]
        except (RuntimeError, ValueError, OSError) as exc:
            return _operation(report, "failed", error=_reason("评论发布后回读失败", exc))
        ids = {value["id"] for value in matches}
        if len(ids) != 1:
            error = "发布后未回读到唯一评论，禁止重试"
            if post_error:
                error += "；" + _reason("评论发布异常", post_error)
            return _operation(report, "failed", error=error)
        comment_id = ids.pop()
        posted = True
    # Publishing a comment and changing status are separate remote operations.
    # A new blocker can appear between them, even if the parent is unchanged.
    latest = _audit(api, report["selectedId"], report["policies"])
    if latest != report:
        return _operation(latest, "aborted", comment_id, "评论已存在，预检结果已变化，未更新状态")
    current_done = candidate["doneStatus"]
    write_error = None
    try:
        api.set_status(item_id, current_done)
    except (RuntimeError, ValueError, OSError) as exc:
        write_error = exc
    try:
        after = _Audit(api).item(item_id)
        after_status = after["status"]["id"]
    except (RuntimeError, ValueError, OSError) as exc:
        return _operation(
            report, "partial", comment_id, _reason("状态写后回读失败", exc)
        )
    if after_status == current_done:
        if write_error:
            return _operation(
                report, "partial", comment_id,
                _reason("状态接口异常，但回读已完成", write_error),
            )
        return _operation(report, "completed", comment_id)
    error = "状态写后回读未达到完成状态"
    if write_error:
        error = _reason("状态更新失败", write_error)
    return _operation(report, "partial" if posted else "failed", comment_id, error)


def run(api, selected_id, *, policies=("ASSOCIATED", "DEPEND_ON"),
        apply_id=None, summary=None):
    try:
        policies = tuple(dict.fromkeys(policies))
        if any(kind not in _POLICY_KINDS for kind in policies):
            raise ValueError("policies 含不支持的关系类型")
    except (TypeError, ValueError) as exc:
        report = {
            "selectedId": selected_id, "policies": [], "candidates": [],
            "errors": [{"scope": "参数", "reason": str(exc)}],
            "ok": False, "operation": None,
        }
        return report
    report = _audit(api, selected_id, policies)
    if apply_id is None:
        return report
    candidate = next(
        (value for value in report["candidates"] if value["id"] == apply_id), None
    )
    if candidate is None:
        return _operation(report, "skipped", error="apply_id 不在预检候选中")
    if not candidate["eligible"]:
        return _operation(report, "skipped", error="候选不满足收尾条件")
    if not isinstance(summary, str) or not summary.strip():
        return _operation(report, "skipped", error="必须提供非空 summary")
    fresh = _audit(api, selected_id, policies)
    if fresh != report:
        return _operation(fresh, "aborted", error="完整预检结果已变化，未执行写入")
    candidate = next(value for value in fresh["candidates"] if value["id"] == apply_id)
    return _apply(api, fresh, candidate, summary)

"""Traverse typed work item relations and track missing evidence."""

SUB = "SUB"
ASSOCIATED = "ASSOCIATED"

_WORK_ITEM_TYPES = frozenset({"task", "req", "bug", "workitem"})
_NON_WORK_ITEM_TYPES = frozenset({"wiki", "document", "commit"})


def _norm_id(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _category(entry):
    return str(entry.get("categoryId") or "").strip().lower()


class Graph:

    def __init__(self, organization_id=None):
        self.organization_id = organization_id
        self.cache = {}            # id -> 事项 dict（None 表示读取失败）
        self.unavailable = set()   # 读取失败的 ID
        self.edges = {}            # (from, to, type) -> {"from","to","type"}
        self.warnings = []
        self.ignored = []
        self.complete = True
        self._sub_children = {}    # SUB 邻接索引（仅供环/冲突检测，随 connect 同步）
        self._sub_parents = {}     # SUB 反向索引

    def get_item(self, ref):
        raise RuntimeError(f"get_item 回调未实现: {ref!r}")

    def records(self, owner_id, relation_type):
        raise RuntimeError(f"records 回调未实现: {owner_id!r} {relation_type!r}")

    def _warn(self, message):
        self.complete = False
        self.warnings.append(message)

    def connect(self, left, right, relation_type):
        left, right = _norm_id(left), _norm_id(right)
        if left is None or right is None:
            return
        key = (left, right, relation_type)
        if key in self.edges:
            return
        self.edges[key] = {"from": left, "to": right, "type": relation_type}
        if relation_type == SUB:
            self._sub_children.setdefault(left, set()).add(right)
            self._sub_parents.setdefault(right, set()).add(left)

    def get_related_item(self, item_id):
        item_id = _norm_id(item_id)
        if item_id is None:
            return None
        if item_id in self.cache:
            return self.cache[item_id]
        item = None
        try:
            raw = self.get_item(item_id)
        except RuntimeError as exc:
            self.unavailable.add(item_id)
            self._warn(f"事项 {item_id} 读取失败: {exc}")
        else:
            if isinstance(raw, dict) and _norm_id(raw.get("id")) is not None:
                raw["id"] = str(raw["id"])
                item = raw
            else:
                self.unavailable.add(item_id)
                self._warn(f"事项 {item_id} 返回数据无效（缺少 id），标记不可用")
        self.cache[item_id] = item
        return item

    def relation_ids(self, item_id, relation_type):
        item_id = _norm_id(item_id)
        if item_id is None:
            return []
        try:
            records = self.records(item_id, relation_type) or []
        except RuntimeError as exc:
            self._warn(f"读取事项 {item_id} 的 {relation_type} 关系失败: {exc}")
            return []
        ids, seen = [], set()
        for record in records:
            if not isinstance(record, dict):
                self._warn(f"事项 {item_id} 的 {relation_type} 关系记录无效: {record!r}")
                continue
            raw_type = record.get("resourceType")
            kind = str(raw_type).strip().lower() if raw_type is not None else ""
            rid = _norm_id(record.get("resourceId"))
            context = (f"事项 {item_id} 的 {relation_type} 关系记录 {record.get('id', '未知')}"
                       f"(resourceType={raw_type!r}, resourceId={record.get('resourceId')!r})")
            if record.get("relationType") and str(record["relationType"]).upper() != relation_type:
                self._warn(f"{context} 的关系方向与请求不符")
            elif kind in _NON_WORK_ITEM_TYPES:
                self.ignored.append(f"{context} 为非工作项，已忽略")
            elif kind and kind not in _WORK_ITEM_TYPES:
                self._warn(f"{context} 的对象类型未知，已跳过")
            elif rid is None:
                self._warn(f"{context} 缺少 resourceId，已跳过")
            elif rid not in seen:
                seen.add(rid)
                ids.append(rid)
        return ids

    def _reaches(self, start, target):
        if start not in self._sub_children:
            return False
        todo, seen = [start], {start}
        while todo:
            node = todo.pop()
            for child in self._sub_children.get(node, ()):
                if child == target:
                    return True
                if child not in seen:
                    seen.add(child)
                    todo.append(child)
        return False

    def _record_sub(self, parent, child, child_item=None, check_cycle=True):
        parent, child = _norm_id(parent), _norm_id(child)
        if parent is None or child is None:
            return
        if (parent, child, SUB) in self.edges:
            return  # 有向无环图中重复发现的同一条边：不算环，也不算冲突
        known = set(self._sub_parents.get(child, ()))
        declared = _norm_id(child_item.get("parentId")) if child_item else None
        if declared is not None:
            known.add(declared)
        known.discard(parent)
        if known:
            self._warn(f"事项 {child} 存在冲突父节点: {'、'.join(sorted(known))} 与 {parent} 不一致")
        if parent == child:
            self._warn(f"检测到子环: {parent} 的 SUB 子关系指向自身")
        elif check_cycle and self._reaches(child, parent):
            self._warn(f"检测到子环: {child} 的子孙 {parent} 又将 {child} 列为子项")
        self.connect(parent, child, SUB)

    def read(self, selected):
        if not isinstance(selected, dict) or _norm_id(selected.get("id")) is None:
            self._warn(f"传入的选中事项无效: {selected!r}")
            return None, []
        start_id = _norm_id(selected["id"])
        selected["id"] = start_id
        self.cache[start_id] = selected

        result, collected = [], set()

        def emit(entry):
            if entry is not None and entry["id"] not in collected:
                collected.add(entry["id"])
                result.append(entry)

        # 1) 上溯：父环由路径集合检测；此阶段登记的边不再重复做子环可达性判断。
        path, path_ids = [selected], {start_id}
        current = selected
        while _category(current) != "req":
            pid = _norm_id(current.get("parentId"))
            if pid is None:
                break
            if pid in path_ids:
                self._warn(f"检测到父环: 事项 {current['id']} 的父节点 {pid} 已在上溯路径中")
                break
            parent = self.get_related_item(pid)
            if parent is None:
                break
            self._record_sub(pid, current["id"], current, check_cycle=False)
            path.append(parent)
            path_ids.add(parent["id"])
            current = parent
        anchor_id = path[-1]["id"]
        for node in reversed(path):  # 锚点在首位，其余自顶向下
            emit(node)

        # 2) 路径每项（含起点）查询 ASSOCIATED；只保留方向与类型，不递归查关联的关联。
        for node in path:
            for ref in self.relation_ids(node["id"], ASSOCIATED):
                target = self.get_related_item(ref)
                if target is None:
                    continue
                self.connect(node["id"], ref, ASSOCIATED)
                emit(target)

        # Iterating the growing result list processes each child once.
        for node in result:
            for child_id in self.relation_ids(node["id"], SUB):
                child = self.get_related_item(child_id)
                self._record_sub(node["id"], child_id, child)
                emit(child)
        return anchor_id, result

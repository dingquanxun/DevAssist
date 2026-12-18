from decimal import Decimal, InvalidOperation
from typing import Any, Optional


def _parse_hours(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    try:
        num = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return num if num.is_finite() and num >= 0 else None


def _record_key(rec: dict[str, Any]) -> tuple[Any, ...]:
    return (
        rec.get("id"),
        rec.get("ownerId"),
        rec.get("date"), rec.get("endDate"),
        rec.get("description"),
        _parse_hours(rec.get("hours")),
    )


def blockers(
    snap: dict[str, Any],
    gap: Decimal,
    task_target: Optional[Decimal],
) -> list[str]:
    reasons: list[str] = []
    for err in snap.get("errors") or []:
        msg = err.get("message") or err.get("type") or "未知错误"
        reasons.append(f"快照存在错误：{msg}")

    seen_ids: set[str] = set()
    for idx, rec in enumerate(snap.get("records") or [], 1):
        rid = rec.get("id")
        if not rid:
            reasons.append(f"第{idx}条明细缺少 id")
        elif rid in seen_ids:
            reasons.append(f"明细 id 重复：{rid}")
        else:
            seen_ids.add(rid)
        if not rec.get("ownerId"):
            reasons.append(f"第{idx}条明细缺少 ownerId")
        if not rec.get("date"):
            reasons.append(f"第{idx}条明细缺少日期")
        if rec.get("hours") is None or str(rec.get("hours")).strip() == "":
            reasons.append(f"第{idx}条明细缺少工时")
        elif _parse_hours(rec.get("hours")) is None:
            reasons.append(f"第{idx}条明细工时非法：{rec.get('hours')}")

    form_actual = snap.get("formActual")
    detail_total = snap.get("detailTotal", Decimal("0"))
    if form_actual is not None and form_actual != detail_total:
        reasons.append(f"表单实际工时({form_actual})与明细总计({detail_total})不符")
    if task_target is not None and detail_total + gap > task_target:
        reasons.append(f"写入后总工时({detail_total + gap})超出任务目标({task_target})")
    return reasons


def verified_record(
    before: dict[str, Any],
    after: dict[str, Any],
    me: str,
    date: str,
    description: str,
    gap: Decimal,
    expected_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if blockers(after, Decimal("0"), None):
        return None
    before_recs = before.get("records") or []
    after_recs = after.get("records") or []
    if len(after_recs) != len(before_recs) + 1:
        return None

    before_map = {r.get("id"): r for r in before_recs if r.get("id")}
    if len(before_map) != len(before_recs):
        return None

    added: list[dict[str, Any]] = []
    for rec in after_recs:
        rid = rec.get("id")
        if rid in before_map:
            if _record_key(rec) != _record_key(before_map[rid]):
                return None
        else:
            added.append(rec)

    if len(added) != 1:
        return None
    rec = added[0]
    if expected_id and rec.get("id") != expected_id:
        return None
    if rec.get("ownerId") != me or rec.get("date") != date:
        return None
    if rec.get("endDate") and rec["endDate"] != date:
        return None
    if rec.get("description") != description:
        return None
    if _parse_hours(rec.get("hours")) != Decimal(str(gap)):
        return None
    return rec

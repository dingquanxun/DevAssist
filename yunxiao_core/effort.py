# -*- coding: utf-8 -*-
"""纯 Python 工时核算与可重放写入。"""
from datetime import date as calendar_date
from decimal import Decimal, InvalidOperation

from .effort_checks import blockers, verified_record


class EffortError(Exception):
    """工时核算输入或数据错误。"""


def _to_hours(value):
    """解析小时为 Decimal（None 返回 None）；非法值抛 EffortError。"""
    if value is None:
        return None
    if isinstance(value, Decimal):
        dec = value
    else:
        try:
            dec = Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            raise EffortError('无效小时值: %r' % (value,))
    if not dec.is_finite() or dec < 0:
        raise EffortError('小时需为有限非负数: %r' % (value,))
    return dec


def _fmt(dec):
    return None if dec is None else str(dec)


def _check_date(date):
    if not isinstance(date, str):
        raise EffortError('日期必须是 YYYY-MM-DD 字符串')
    try:
        calendar_date.fromisoformat(date)
    except ValueError:
        raise EffortError('日期格式无效: %r' % (date,))
    return date


def _check_description(description):
    if not isinstance(description, str) or not description.strip():
        raise EffortError('说明不能为空')
    return description.strip()


def _rec_date(record):
    start = record.get('gmtStart')
    if isinstance(start, str) and len(start) >= 10:
        return start[:10]
    return None


def _field_hours(data, field, scope, errors):
    raw = data.get(field)
    if raw is None:
        errors.append({'type': '值为空',
                       'message': '%s字段 %s 为空' % (scope, field)})
        return None
    try:
        return _to_hours(raw)
    except EffortError as exc:
        errors.append({'type': '值无效',
                       'message': '%s字段 %s: %s' % (scope, field, exc)})
        return None


# ---------------------------------------------------------------- audit ----

def _audit_one(api, item_id, seen_record):
    errors, notes = [], []
    try:
        data = api.get(item_id)
    except RuntimeError as exc:
        errors.append({'type': '读取失败',
                       'message': '无权读取事项 %s: %s' % (item_id, exc)})
        item = {'id': item_id, 'self': None, 'rollup': None, 'detail': None,
                'errors': errors, 'notes': notes}
        return item, None, None

    self_est = _field_hours(data, 'estimate', '自身', errors)
    self_act = _field_hours(data, 'actual', '自身', errors)
    roll_est = _field_hours(data, 'rollupEstimate', '汇总', errors)
    roll_act = _field_hours(data, 'rollupActual', '汇总', errors)

    persons, records = {}, []
    detail_total = Decimal('0')
    try:
        recs = api.records(item_id)
    except RuntimeError as exc:
        errors.append({'type': '读取失败',
                       'message': '无权读取明细 %s: %s' % (item_id, exc)})
        recs = None

    if recs is not None:
        for rec in recs:
            rid = rec.get('id')
            owner = (rec.get('owner') or {}).get('id')
            if not rid or not owner:
                errors.append({'type': '关键字段未知',
                               'message': '记录缺少 id 或 owner'})
            try:
                hours = _to_hours(rec.get('actualTime'))
                if hours is None:
                    raise EffortError('缺少实际小时数')
            except EffortError as exc:
                errors.append({'type': '明细值无效',
                               'message': '记录 %s: %s' % (rid, exc)})
                hours = None
            date = _rec_date(rec)
            if date is None:
                errors.append({'type': '关键字段未知',
                               'message': '记录 %s 缺少 gmtStart' % (rid,)})
            desc = rec.get('description')
            records.append({'id': rid, 'ownerId': owner, 'hours': _fmt(hours),
                            'date': date, 'description': desc})
            key = (rid, owner, _fmt(hours), date, desc)
            if rid is not None:
                if rid in seen_record:
                    kind = '重复记录' if seen_record[rid] == key else '冲突记录'
                    errors.append({'type': kind,
                                   'message': '记录 %s 重复/冲突' % (rid,)})
                    continue
                else:
                    seen_record[rid] = key
            if hours is not None and owner is not None:
                detail_total += hours
                stat = persons.setdefault(str(owner),
                                          {'hours': Decimal('0'), 'records': 0})
                stat['hours'] += hours
                stat['records'] += 1
        if self_act is not None and detail_total != self_act:
            errors.append({'type': '明细与实际不符',
                           'message': '明细合计 %s 与自身实际 %s 不符'
                                      % (detail_total, self_act)})
        if recs and self_act is None and all(error['type'] == '值为空' for error in errors):
            notes.append('表单实际为空，按明细核算该项自身工时')
            self_act = detail_total

    item = {
        'id': item_id, 'number': data.get('serialNumber'),
        'self': {'estimate': _fmt(self_est), 'actual': _fmt(self_act),
                 'actualSource': ('records' if notes else 'field') if self_act is not None else None},
        'rollup': {'estimate': _fmt(roll_est), 'actual': _fmt(roll_act)},
        'detail': {
            'total': _fmt(detail_total) if recs is not None else None,
            'persons': {k: {'hours': _fmt(v['hours']), 'records': v['records']}
                        for k, v in persons.items()},
            'records': records,
        },
        'errors': errors,
        'notes': notes,
    }
    return item, self_est, self_act


def audit(api, ids):
    """逐项审计工时：区分自身/汇总/明细统计，合计只加自身，不对汇总相加。"""
    items = []
    total_estimate = Decimal('0')
    total_actual = Decimal('0')
    complete = True
    seen_record = {}
    for item_id in dict.fromkeys(ids):
        item, est, act = _audit_one(api, item_id, seen_record)
        items.append(item)
        if est is None or act is None:
            complete = False
        total_estimate += est if est is not None else Decimal('0')
        total_actual += act if act is not None else Decimal('0')
    notes = [] if complete else ['存在数据不完整的项，合计可能偏低']
    return {'items': items, 'complete': complete and not any(i['errors'] for i in items),
            'selfTotal': {'estimate': _fmt(total_estimate),
                          'actual': _fmt(total_actual)},
            'notes': notes}


# ------------------------------------------------------------ reconcile ----

def _snapshot(api, item_id, me):
    """读取并解析事项与明细；权限失败抛 EffortError，数据问题记入 errors。"""
    errors, notes = [], []
    try:
        data = api.get(item_id)
    except RuntimeError as exc:
        raise EffortError('无权读取事项 %s: %s' % (item_id, exc))
    estimate = _to_hours(data.get('estimate'))
    form_actual = _to_hours(data.get('actual'))
    if estimate is None:
        notes.append('预计工时未填写')
    if form_actual is None:
        notes.append('实际工时表单未填写')
    try:
        recs = api.records(item_id)
    except RuntimeError as exc:
        raise EffortError('无权读取明细 %s: %s' % (item_id, exc))

    mine, all_recs = [], []
    detail_total = Decimal('0')
    my_registered = Decimal('0')
    for rec in recs:
        rid = rec.get('id')
        owner = (rec.get('owner') or {}).get('id')
        if rid is None or owner is None:
            errors.append({'type': '关键字段未知',
                           'message': '记录缺少 id 或 owner'})
        try:
            hours = _to_hours(rec.get('actualTime'))
        except EffortError as exc:
            errors.append({'type': '明细值无效',
                           'message': '记录 %s: %s' % (rid, exc)})
            hours = None
        entry = {'id': rid, 'ownerId': owner, 'hours': _fmt(hours),
                 'date': _rec_date(rec), 'endDate': str(rec.get('gmtEnd') or '')[:10],
                 'description': rec.get('description')}
        all_recs.append(entry)
        if hours is not None:
            detail_total += hours
        if owner == me:
            mine.append(entry)
            if hours is not None:
                my_registered += hours
    all_recs.sort(key=lambda row: str(row['id']))
    mine.sort(key=lambda row: str(row['id']))
    if recs and form_actual is None:
        notes.append('表单实际为空，按明细核算实际工时')
    return {'estimate': estimate, 'formActual': form_actual,
            'detailTotal': detail_total, 'myRegistered': my_registered,
            'mine': mine, 'records': all_recs,
            'errors': errors, 'notes': notes}


def _failed(item_id, me, message):
    return {'itemId': item_id, 'personId': me, 'status': 'failed',
            'added': '0', 'recordId': None, 'planned': None,
            'detailBefore': [], 'detailAfter': [], 'notes': [],
            'errors': [{'type': '读取失败', 'message': message}],
            'estimate': None, 'formActual': None, 'detailActual': None,
            'myRegistered': None, 'estimateActual': None,
            'personalTarget': None, 'taskTarget': None, 'remaining': None}


def _base(item_id, me, snap, personal, task, est_actual):
    known = snap['formActual']
    if known is None and snap['records']:
        known = snap['detailTotal']
    target = task if task is not None else est_actual if est_actual is not None else snap['estimate']
    remaining = target - known if (target is not None and known is not None) else None
    personal_remaining = None if personal is None else personal - snap['myRegistered']
    return {
        'itemId': item_id, 'personId': me,
        'estimate': _fmt(snap['estimate']),
        'formActual': _fmt(snap['formActual']),
        'detailActual': _fmt(snap['detailTotal']),
        'myRegistered': _fmt(snap['myRegistered']),
        'estimateActual': _fmt(est_actual),
        'personalTarget': _fmt(personal),
        'taskTarget': _fmt(task),
        'remaining': _fmt(remaining), 'personalRemaining': _fmt(personal_remaining),
        'allRecordsBefore': list(snap['records']),
        'status': None, 'added': '0', 'recordId': None, 'planned': None,
        'detailBefore': list(snap['mine']),
        'detailAfter': list(snap['mine']),
        'notes': [], 'errors': [],
    }


def reconcile(api, item_id, *, personal_target=None, task_target=None,
              estimate_actual=None, date=None, description=None, apply=False):
    """核对/补登本人工时差额。目标均指该事项整个周期内累计小时数。"""
    personal = None if personal_target is None else _to_hours(personal_target)
    task = None if task_target is None else _to_hours(task_target)
    est_actual = None if estimate_actual is None else _to_hours(estimate_actual)
    if personal is not None and task is not None and personal > task:
        raise EffortError('个人目标不得超出任务目标')
    if date is not None:
        date = _check_date(date)
    if description is not None:
        description = _check_description(description)
    if apply and personal is not None:
        if date is None:
            raise EffortError('apply 写入需要日期')
        if description is None:
            raise EffortError('apply 写入需要说明')

    me = None
    try:
        me = api.me()
        snap = _snapshot(api, item_id, me)
    except (RuntimeError, EffortError) as exc:
        return _failed(item_id, me, str(exc))
    result = _base(item_id, me, snap, personal, task, est_actual)
    result['errors'].extend(snap['errors'])
    result['notes'].extend(snap['notes'])

    if personal is None:
        # 缺个人目标：默认只核对；任务目标单独不得写。
        if task is not None:
            result['notes'].append('仅提供任务目标，只核对不写入')
        result['status'] = 'failed' if apply else 'preview'
        result['notes'].extend(blockers(snap, Decimal('0'), task))
        return result

    gap = personal - snap['myRegistered']
    result['planned'] = _fmt(gap)
    if gap < 0:
        result['status'] = 'failed'
        result['errors'].append({
            'type': '不得减少工时',
            'message': '个人目标 %s 低于已登记 %s，不减少已有工时'
                       % (personal, snap['myRegistered'])})
        return result
    failures = blockers(snap, gap, task)
    if failures:
        result['status'] = 'failed'
        result['errors'].extend({'type': '核对失败', 'message': msg} for msg in failures)
        return result
    result['proposed'] = {'ownerId': me, 'date': date, 'hours': _fmt(gap), 'description': description}
    if not apply:
        result['status'] = 'preview'
        return result
    if gap == 0:
        result['status'] = 'written'
        result['added'] = '0'
        result['notes'].append('无差额，不新增工时')
        return result

    # 实际新增前重读，关键数据不完整或冲突不写。
    try:
        snap2 = _snapshot(api, item_id, me)
    except EffortError as exc:
        result['status'] = 'failed'
        result['errors'].append({'type': '读取失败',
                                 'message': '写入前重读失败: %s' % exc})
        return result
    if (snap2['myRegistered'] != snap['myRegistered']
            or snap2['mine'] != snap['mine']
            or snap2['records'] != snap['records']
            or snap2['formActual'] != snap['formActual']
            or snap2['estimate'] != snap['estimate']):
        result['status'] = 'failed'
        result['errors'].append({'type': '字段冲突',
                                 'message': '写入前关键数据发生变化，不写入'})
        return result
    if blockers(snap2, gap, task):
        result['status'] = 'failed'
        result['notes'].append('关键数据不完整，不写入')
        return result

    if api.me() != me:
        result['status'] = 'failed'
        result['notes'].append('当前账号发生变化，未登记')
        return result
    # Read back even when the create request timed out.
    write_error = None
    new_id = None
    try:
        new_id = api.add(item_id, str(gap), date, description)
    except (RuntimeError, TimeoutError) as exc:
        write_error = str(exc)
    try:
        snap3 = _snapshot(api, item_id, me)
    except EffortError as exc:
        result['status'] = 'pending_recheck'
        result['errors'].append({'type': '回读失败', 'message': str(exc)})
        result['notes'].append('写入后回读失败，待复核，禁止同次重试')
        return result
    result['detailAfter'] = list(snap3['mine'])
    result['allRecordsAfter'] = snap3['records']
    result['detailActualAfter'] = _fmt(snap3['detailTotal'])
    result['myRegisteredAfter'] = _fmt(snap3['myRegistered'])
    new_rec = verified_record(snap2, snap3, me, date, description, gap, new_id)
    if new_rec is not None:
        result['status'] = 'written'
        result['added'] = str(gap)
        result['recordId'] = new_rec['id']
        if write_error:
            result['notes'].append('写入超时或接口报错，回读确认成功')
    else:
        result['status'] = 'pending_recheck'
        result['recordId'] = new_id
        result['notes'].append('写入未确认%s，待复核，禁止同次重试'
                               % ('（接口异常）' if write_error else ''))
    return result

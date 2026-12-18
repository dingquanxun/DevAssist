# -*- coding: utf-8 -*-
import unittest

from yunxiao_core.effort import audit, reconcile, EffortError


class FakeAPI:
    def __init__(self):
        self.items = {}
        self.record_data = {}
        self.person = 'me'
        self.next_id = [100]
        self.add_calls = []
        self.add_mode = 'normal'  # normal / timeout_written / timeout_lost
        self.get_fail = set()
        self.records_fail = set()
        self.on_get_call = {}     # 第 n 次 get 前执行的钩子
        self.on_records_call = {}  # 第 n 次 records 前执行的钩子
        self._get_calls = 0
        self._records_calls = 0

    def get(self, item_id):
        self._get_calls += 1
        if item_id in self.get_fail:
            raise RuntimeError('无权读取 ' + item_id)
        hook = self.on_get_call.get(self._get_calls)
        if hook:
            hook()
        return dict(self.items[item_id])

    def records(self, item_id):
        self._records_calls += 1
        if item_id in self.records_fail:
            raise RuntimeError('无权读取明细 ' + item_id)
        hook = self.on_records_call.get(self._records_calls)
        if hook:
            hook()
        return [dict(r) for r in self.record_data.get(item_id, [])]

    def me(self):
        return self.person

    def add(self, item_id, hours, date, description):
        self.add_calls.append((item_id, hours, date, description))
        if self.add_mode == 'timeout_written':
            rid = self._insert(item_id, hours, date, description)
            raise RuntimeError('写入超时: %s' % rid)
        if self.add_mode == 'timeout_lost':
            raise RuntimeError('写入超时，未落库')
        return self._insert(item_id, hours, date, description)

    def _insert(self, item_id, hours, date, description):
        rid = 'r%d' % self.next_id[0]
        self.next_id[0] += 1
        rec = {'id': rid, 'owner': {'id': self.person},
               'actualTime': hours,
               'gmtStart': date + 'T10:00:00Z',
               'gmtEnd': date + 'T11:00:00Z',
               'description': description}
        self.record_data.setdefault(item_id, []).append(rec)
        if self.items[item_id].get("actual") is not None:
            self.items[item_id]["actual"] = str(int(self.items[item_id]["actual"]) + int(hours))
        return rid


def make_api():
    api = FakeAPI()
    api.items['parent'] = {
        'id': 'parent', 'serialNumber': 'S-P', 'estimate': '8', 'actual': '40',
        'rollupEstimate': '20', 'rollupActual': '60'}
    api.items['child'] = {
        'id': 'child', 'serialNumber': 'S-C', 'estimate': '5', 'actual': '5',
        'rollupEstimate': '5', 'rollupActual': '5'}
    api.record_data['parent'] = [
        {'id': 'r1', 'owner': {'id': 'p1'}, 'actualTime': '10',
         'gmtStart': '2026-02-01T10:00:00Z', 'gmtEnd': '2026-02-01T11:00:00Z',
         'description': '父项投入'},
    ]
    api.record_data['child'] = [
        {'id': 'r2', 'owner': {'id': 'p1'}, 'actualTime': '2',
         'gmtStart': '2026-02-02T10:00:00Z', 'gmtEnd': '2026-02-02T11:00:00Z',
         'description': '子项投入'},
        {'id': 'r3', 'owner': {'id': 'p2'}, 'actualTime': '3',
         'gmtStart': '2026-02-03T10:00:00Z', 'gmtEnd': '2026-02-03T11:00:00Z',
         'description': '他人投入'},
    ]
    return api


class TestAudit(unittest.TestCase):
    def test_dedup_and_self_total(self):
        api = make_api()
        result = audit(api, ['parent', 'child', 'parent'])
        self.assertEqual(len(result['items']), 2)
        self.assertEqual(result['selfTotal']['estimate'], '13')
        self.assertEqual(result['selfTotal']['actual'], '45')
        self.assertEqual(result['items'][0]['self']['actual'], '40')
        self.assertEqual(result['items'][0]['rollup']['actual'], '60')
        self.assertEqual(result['notes'], [])

    def test_self_not_rollup(self):
        api = make_api()
        result = audit(api, ['parent'])
        self.assertEqual(result['selfTotal']['actual'], '40')

    def test_detail_4_plus_6(self):
        api = make_api()
        api.items['t1'] = {'id': 't1', 'serialNumber': 'S1', 'estimate': '8',
                           'actual': '10', 'rollupEstimate': '8',
                           'rollupActual': '10'}
        api.record_data['t1'] = [
            {'id': 'a1', 'owner': {'id': 'p1'}, 'actualTime': '4',
             'gmtStart': '2026-02-01T10:00:00Z',
             'gmtEnd': '2026-02-01T11:00:00Z', 'description': '做A'},
            {'id': 'a2', 'owner': {'id': 'p2'}, 'actualTime': '6',
             'gmtStart': '2026-02-02T10:00:00Z',
             'gmtEnd': '2026-02-02T11:00:00Z', 'description': '做B'},
        ]
        result = audit(api, ['t1'])
        item = result['items'][0]
        self.assertEqual(item['detail']['total'], '10')
        self.assertEqual(item['detail']['persons']['p1']['hours'], '4')
        self.assertEqual(item['detail']['persons']['p2']['hours'], '6')
        self.assertEqual(item['detail']['persons']['p1']['records'], 1)
        self.assertEqual([r['id'] for r in item['detail']['records']],
                         ['a1', 'a2'])
        self.assertEqual(item['errors'], [])
        self.assertEqual(item['detail']['records'][0]['date'], '2026-02-01')

    def test_no_permission(self):
        api = make_api()
        api.get_fail = {'parent'}
        result = audit(api, ['parent'])
        types = [e['type'] for e in result['items'][0]['errors']]
        self.assertIn('读取失败', types)

    def test_empty_value_mismatch_and_invalid(self):
        api = make_api()
        api.items['e1'] = {'id': 'e1', 'serialNumber': 'S', 'estimate': None,
                           'actual': None, 'rollupEstimate': None,
                           'rollupActual': None}
        api.record_data['e1'] = [
            {'id': 'b1', 'owner': {'id': 'p1'}, 'actualTime': '3',
             'gmtStart': '2026-02-01T10:00:00Z',
             'gmtEnd': '2026-02-01T11:00:00Z', 'description': 'x'}]
        api.items['e2'] = {'id': 'e2', 'serialNumber': 'S', 'estimate': '4',
                           'actual': '4', 'rollupEstimate': '4',
                           'rollupActual': '4'}
        api.record_data['e2'] = [
            {'id': 'b2', 'owner': {'id': 'p1'}, 'actualTime': 'abc',
             'gmtStart': '2026-02-01T10:00:00Z',
             'gmtEnd': '2026-02-01T11:00:00Z', 'description': 'y'}]
        result = audit(api, ['e1', 'e2'])
        types1 = [e['type'] for e in result['items'][0]['errors']]
        types2 = [e['type'] for e in result['items'][1]['errors']]
        self.assertIn('值为空', types1)
        self.assertIn('明细与实际不符', types2)
        self.assertIn('明细值无效', types2)
        self.assertIn('按明细核算', ''.join(result['items'][0]['notes']))
        self.assertNotEqual(result['notes'], [])

    def test_duplicate_and_conflict_records(self):
        api = make_api()
        rec = {'id': 'd1', 'owner': {'id': 'p1'}, 'actualTime': '2',
               'gmtStart': '2026-02-01T10:00:00Z',
               'gmtEnd': '2026-02-01T11:00:00Z', 'description': '同'}
        rec2 = dict(rec, actualTime='3', description='异')
        for iid, est, act in [('x1', '2', '2'), ('x2', '2', '5'),
                              ('x3', '2', '2')]:
            api.items[iid] = {'id': iid, 'serialNumber': 'S', 'estimate': est,
                              'actual': act, 'rollupEstimate': est,
                              'rollupActual': act}
        api.record_data['x1'] = [dict(rec)]
        api.record_data['x2'] = [dict(rec2)]
        api.record_data['x3'] = [dict(rec)]
        result = audit(api, ['x1', 'x2', 'x3'])
        types = [e['type'] for e in result['items'][1]['errors']]
        types2 = [e['type'] for e in result['items'][2]['errors']]
        self.assertIn('冲突记录', types)
        self.assertIn('重复记录', types2)

    def test_unknown_key_fields(self):
        api = make_api()
        api.items['u1'] = {'id': 'u1', 'serialNumber': 'S', 'estimate': '1',
                           'actual': '1', 'rollupEstimate': '1',
                           'rollupActual': '1'}
        api.record_data['u1'] = [{'owner': {'id': 'p1'}, 'actualTime': '1',
                              'gmtStart': None, 'gmtEnd': None,
                              'description': '缺字段'}]
        result = audit(api, ['u1'])
        types = [e['type'] for e in result['items'][0]['errors']]
        self.assertEqual(types.count('关键字段未知'), 2)


class TestReconcile(unittest.TestCase):
    def setUp(self):
        self.api = make_api()
        self.api.items['t1'] = {'id': 't1', 'serialNumber': 'S1',
                                'estimate': '8', 'actual': '10',
                                'rollupEstimate': '8', 'rollupActual': '10'}
        self.api.record_data['t1'] = [
            {'id': 'm1', 'owner': {'id': 'me'}, 'actualTime': '4',
             'gmtStart': '2026-02-01T10:00:00Z',
             'gmtEnd': '2026-02-01T11:00:00Z', 'description': '已登记'},
            {'id': 'm2', 'owner': {'id': 'p2'}, 'actualTime': '6',
             'gmtStart': '2026-02-02T10:00:00Z',
             'gmtEnd': '2026-02-02T11:00:00Z', 'description': '他人'}]

    def test_preview(self):
        r = reconcile(self.api, 't1', personal_target='10')
        self.assertEqual(r['status'], 'preview')
        self.assertEqual(r['myRegistered'], '4')
        self.assertEqual(r['planned'], '6')
        self.assertEqual(r['added'], '0')
        self.assertEqual(self.api.add_calls, [])
        self.assertEqual(r['personId'], 'me')

    def test_write_success(self):
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-05', description='补差额', apply=True)
        self.assertEqual(r['status'], 'written')
        self.assertEqual(r['added'], '6')
        self.assertIsNotNone(r['recordId'])
        self.assertEqual(len(r['detailBefore']), 1)
        self.assertEqual(len(r['detailAfter']), 2)
        self.assertEqual(self.api.add_calls,
                         [('t1', '6', '2026-02-05', '补差额')])

    def test_timeout_written_confirmed(self):
        self.api.add_mode = 'timeout_written'
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-05', description='补差额', apply=True)
        self.assertEqual(r['status'], 'written')
        self.assertEqual(r['added'], '6')
        self.assertIsNotNone(r['recordId'])
        self.assertIn('超时', ''.join(r['notes']))
        self.assertEqual(r['myRegistered'], '4')

    def test_timeout_pending_recheck(self):
        self.api.add_mode = 'timeout_lost'
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-05', description='补差额', apply=True)
        self.assertEqual(r['status'], 'pending_recheck')
        self.assertIn('待复核', ''.join(r['notes']))
        self.assertIn('禁止同次重试', ''.join(r['notes']))
        self.assertEqual(len(self.api.add_calls), 1)  # 未重试

    def test_second_call_adds_zero(self):
        reconcile(self.api, 't1', personal_target='10',
                  date='2026-02-05', description='补差额', apply=True)
        n = len(self.api.add_calls)
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-06', description='再次核对', apply=True)
        self.assertEqual(r['status'], 'written')
        self.assertEqual(r['added'], '0')
        self.assertEqual(len(self.api.add_calls), n)

    def test_no_permission(self):
        self.api.get_fail = {'t1'}
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-05', description='x', apply=True)
        self.assertEqual(r['status'], 'failed')
        self.assertEqual(self.api.add_calls, [])
        self.api.get_fail = set()
        self.api.records_fail = {'t1'}
        r = reconcile(self.api, 't1', personal_target='10', date='2026-02-05', description='补登', apply=True)
        self.assertEqual(r['status'], 'failed')

    def test_field_conflict_before_write(self):
        self.api.on_get_call = {
            2: lambda: self.api.items['t1'].update(actual='12')}
        r = reconcile(self.api, 't1', personal_target='10',
                      date='2026-02-05', description='补差额', apply=True)
        self.assertEqual(r['status'], 'failed')
        types = [e['type'] for e in r['errors']]
        self.assertIn('字段冲突', types)
        self.assertEqual(self.api.add_calls, [])

    def test_task_target_only(self):
        r = reconcile(self.api, 't1', task_target='10',
                      date='2026-02-05', description='x', apply=True)
        self.assertEqual(r['status'], 'failed')
        self.assertEqual(self.api.add_calls, [])
        self.assertIn('任务目标', ''.join(r['notes']))
        r2 = reconcile(self.api, 't1', task_target='10')
        self.assertEqual(r2['status'], 'preview')

    def test_validation_errors(self):
        with self.assertRaises(EffortError):
            reconcile(self.api, 't1', personal_target='-1')
        with self.assertRaises(EffortError):
            reconcile(self.api, 't1', personal_target='abc')
        with self.assertRaises(EffortError):
            reconcile(self.api, 't1', personal_target='5', date='2026/02/01')
        with self.assertRaises(EffortError):
            reconcile(self.api, 't1', personal_target='5', description='  ')
        with self.assertRaises(EffortError):
            reconcile(self.api, 't1', personal_target='6', task_target='5')

    def test_no_reduce_existing(self):
        r = reconcile(self.api, 't1', personal_target='2',
                      date='2026-02-05', description='x', apply=True)
        self.assertEqual(r['status'], 'failed')
        types = [e['type'] for e in r['errors']]
        self.assertIn('不得减少工时', types)
        self.assertEqual(self.api.add_calls, [])

    def test_parent_child_with_other_person_and_timeout_replay(self):
        api = make_api()
        for key, rollup in [("parent", "40"), ("child", "20"), ("third", "4")]:
            value = "4" if key == "third" else "20"
            api.items[key] = dict(id=key, estimate=value, actual=value,
                                  rollupEstimate=rollup, rollupActual=rollup)
            api.record_data[key] = [dict(id=key + "-entry", owner={"id": "other"},
                                         actualTime=value, gmtStart="2026-02-04", description="已登")]
        self.assertEqual(audit(api, ["parent", "child"])["selfTotal"]["actual"], "40")
        api.add_mode = "timeout_written"
        for expected in ("6", "0"):
            report = reconcile(api, "third", personal_target="6", task_target="10",
                               date="2026-02-05", description="补登", apply=True)
            self.assertEqual(report["added"], expected)
        self.assertEqual(len(api.add_calls), 1)
        self.assertEqual(audit(api, ["parent", "child", "third"])["selfTotal"]["actual"], "50")

    def test_form_empty_uses_details(self):
        self.api.items['t1']['actual'] = None
        r = reconcile(self.api, 't1', personal_target='10')
        self.assertEqual(r['myRegistered'], '4')
        self.assertEqual(r['detailActual'], '10')
        self.assertIn('表单实际为空', ''.join(r['notes']))

    def test_targets_and_remaining(self):
        r = reconcile(self.api, 't1', personal_target='12',
                      estimate_actual='11')
        self.assertEqual(r['estimate'], '8')
        self.assertEqual(r['estimateActual'], '11')
        self.assertEqual(r['formActual'], '10')
        self.assertEqual(r['remaining'], '1')
        self.assertEqual(r['personalRemaining'], '8')


if __name__ == '__main__':
    unittest.main()

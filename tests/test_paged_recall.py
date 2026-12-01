import json
from dataclasses import replace

from brewrescue.flow import Desk
from brewrescue.model import Conflict, ContractError, Missing, Request
from tests.fixture import Base


def row(key, group, ends=20000, rev=1):
    return {
        'key': key, 'revision': rev, 'title': '蒸汽阀急修到店', 'body': '蒸汽阀急修现场处理',
        'region': 'central', 'group': group, 'roles': [], 'tags': ['蒸汽阀', '急修'],
        'facets': {'class': '急修'}, 'starts': 1, 'ends': ends,
        'attributes': {
            'load': [{'source': 'a', 'at': 11998, 'seconds': 30},
                     {'source': 'b', 'at': 11999, 'seconds': 40}],
            'capacity': 5, 'arrival_minutes': 10}}


def policy(group_cap=2, urgent_horizon=4000, pageable=True):
    return {
        'aliases': {},
        'selection': {'group_cap': group_cap, 'pageable': pageable,
                      'reserves': {}, 'urgent_horizon': urgent_horizon},
        'guard': {'duration': 300, 'required_facets': ['class']},
        'signal': {}, 'operation': {}}


def ask(limit=2, request_id='WO-PAGED', **extra):
    return {'query': '蒸汽阀', 'at': 12000, 'limit': limit, 'request_id': request_id,
            'facets': {'class': '急修'}, 'pageable': True, **extra}


def catalog(records, group_cap=2, urgent_horizon=4000):
    return {'expected_epoch': 0, 'operator': 'desk', 'records': records,
            'policy': policy(group_cap, urgent_horizon)}


def walk(desk, first_request):
    pages, response = [], desk.find(first_request)
    while True:
        pages.append(response)
        cursor = response['paging']['next_cursor']
        if cursor is None:
            return pages
        response = desk.find({**first_request, 'cursor': cursor})


def page_keys(pages):
    return [item['key'] for page in pages for item in page['items']]


class TestContinuousManifest(Base):
    def publish_set(self, keys_groups, group_cap=2, urgent_horizon=4000):
        records = [row(key, group) for key, group in keys_groups]
        self.epoch = self.desk.catalog.promote(catalog(records, group_cap, urgent_horizon))['epoch']

    def test_first_page_freezes_manifest_bound_to_work_order_page_size_epoch(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'), ('b1', 'bravo')], group_cap=2)
        first = self.desk.find(ask())
        bound = first['paging']['bound']
        self.assertEqual(bound['request_id'], 'WO-PAGED')
        self.assertEqual(bound['page_size'], 2)
        self.assertEqual(bound['epoch'], self.epoch)
        self.assertEqual(first['paging']['page'], 1)
        self.assertTrue(first['paging']['next_cursor'])

    def test_qualified_candidates_cross_pages_without_duplicate_or_gap(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('b2', 'bravo')], group_cap=2)
        pages = walk(self.desk, ask())
        keys = page_keys(pages)
        self.assertEqual(len(keys), len(set(keys)))           # 无重
        self.assertEqual(set(keys), {'a1', 'a2', 'b1', 'b2'})  # 无漏
        self.assertTrue(pages[-1]['paging']['exhausted'])

    def test_group_cap_accumulates_across_pages_and_only_blocks_beyond_cap(self):
        # cap=1：每组仅第一名可交付，后续同组候选整批排除并说明原因。
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('c1', 'charlie')], group_cap=1)
        pages = walk(self.desk, ask())
        keys = page_keys(pages)
        self.assertEqual(set(keys), {'a1', 'b1', 'c1'})
        capped = {c['key'] for page in pages for c in page['paging']['capped']}
        self.assertEqual(capped, {'a2'})
        # 分组名额跨页累计：alpha 始终只占 1。
        self.assertEqual(pages[-1]['paging']['group_spending']['alpha'], 1)

    def test_withdrawal_between_pages_releases_slot_and_names_replacement(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha', ),
                          ('b1', 'bravo'), ('c1', 'charlie')], group_cap=1)
        first = self.desk.find(ask())
        self.assertEqual([i['key'] for i in first['items']], ['a1', 'b1'])
        self.desk.catalog.hold({'expected_epoch': self.epoch, 'key': 'a1', 'revision': 1,
                                'blocked': True, 'reason': '资质复核暂停', 'operator': 'desk'})
        second = self.desk.find({**ask(), 'cursor': first['paging']['next_cursor']})
        # 撤下生效，a1 不再出现在任何后续页。
        self.assertNotIn('a1', [i['key'] for i in second['items']])
        notice = next(n for n in second['paging']['withdrawn'] if n['key'] == 'a1')
        self.assertEqual(notice['reason'], 'LIVE_HOLD')
        self.assertEqual(notice['replacement']['mode'], 'PENDING_REPLACEMENT')
        self.assertIn('a2', notice['replacement']['queued'])
        # 名额撤下后释放，同组 a2 获得补位机会。
        self.assertIn('a2', [i['key'] for i in second['items']])

    def test_urgent_candidate_front_inserts_only_with_free_slot_and_horizon(self):
        # a2 剩余时限 2000 秒，落在 urgent_horizon=4000 内；先被 cap 挡住，名额释放后前插。
        records = [row('a1', 'alpha'), row('a2', 'alpha', ends=14000),
                   row('b1', 'bravo'), row('c1', 'charlie')]
        self.epoch = self.desk.catalog.promote(catalog(records, group_cap=1))['epoch']
        first = self.desk.find(ask())
        self.desk.catalog.hold({'expected_epoch': self.epoch, 'key': 'a1', 'revision': 1,
                                'blocked': True, 'reason': '停办', 'operator': 'desk'})
        second = self.desk.find({**ask(), 'cursor': first['paging']['next_cursor']})
        promoted = {p['key'] for p in second['paging']['promotions']}
        self.assertIn('a2', promoted)
        a2 = next(item for item in second['items'] if item['key'] == 'a2')
        self.assertEqual(a2['page_note'], 'URGENT_ARRIVAL_COMMITMENT')

    def test_non_urgent_overflow_waits_for_slot_without_displacing_queue(self):
        # urgent_horizon 收紧到 1 秒：a2 不再紧急，只能在名额释放后按序补位，不前插标记。
        records = [row('a1', 'alpha'), row('a2', 'alpha', ends=14000),
                   row('b1', 'bravo'), row('c1', 'charlie')]
        self.epoch = self.desk.catalog.promote(catalog(records, group_cap=1, urgent_horizon=1))['epoch']
        first = self.desk.find(ask())
        self.desk.catalog.hold({'expected_epoch': self.epoch, 'key': 'a1', 'revision': 1,
                                'blocked': True, 'reason': '停办', 'operator': 'desk'})
        second = self.desk.find({**ask(), 'cursor': first['paging']['next_cursor']})
        self.assertEqual(second['paging']['promotions'], [])
        self.assertNotIn('a2', [i['key'] for i in second['items'] if i.get('page_note')])

    def test_cursor_rejects_changed_work_order_page_size_and_tampering(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'), ('b1', 'bravo')], group_cap=2)
        cursor = self.desk.find(ask())['paging']['next_cursor']
        with self.assertRaisesRegex(Conflict, 'PAGE_CURSOR_REQUEST_MISMATCH'):
            self.desk.find({**ask(), 'cursor': cursor, 'request_id': 'OTHER-WO'})
        with self.assertRaisesRegex(Conflict, 'PAGE_SIZE_MISMATCH'):
            self.desk.find({**ask(), 'cursor': cursor, 'limit': 3})
        with self.assertRaisesRegex(ContractError, 'PAGE_CURSOR_TAMPERED|INVALID_PAGE_CURSOR'):
            self.desk.find({**ask(), 'cursor': cursor[:-4] + 'zzzz'})

    def test_unknown_ledger_raises_missing(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'), ('b1', 'bravo')], group_cap=2)
        cursor = self.desk.find(ask())['paging']['next_cursor']
        body, tag = cursor.split('.')
        import base64
        from brewrescue.paged_recall.cursor import seal
        payload = json.loads(base64.urlsafe_b64decode(body + '=='))
        payload['ledger'] = '0' * 32
        forged = seal(payload, self.desk.page_secret)
        with self.assertRaises(Missing):
            self.desk.find({**ask(), 'cursor': forged})

    def test_ledger_and_cursor_survive_restart_with_same_binding(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('b2', 'bravo')], group_cap=2)
        cursor = self.desk.find(ask())['paging']['next_cursor']
        reopened = self.restart()
        second = reopened.find({**ask(), 'cursor': cursor})
        self.assertEqual([i['key'] for i in second['items']], ['b1', 'b2'])
        self.assertFalse(second['paging']['generation_drifted'])

    def test_epoch_change_is_readjudicated_not_rejected_and_keeps_frozen_order(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('c1', 'charlie')], group_cap=1)
        cursor = self.desk.find(ask())['paging']['next_cursor']
        self.desk.catalog.hold({'expected_epoch': self.epoch, 'key': 'a1', 'revision': 1,
                                'blocked': True, 'reason': '停办', 'operator': 'desk'})
        second = self.desk.find({**ask(), 'cursor': cursor})
        self.assertTrue(second['paging']['generation_drifted'])
        self.assertEqual(second['paging']['bound']['epoch'], self.epoch)
        self.assertGreater(second['paging']['current_epoch'], self.epoch)

    def test_non_pageable_policy_rejects_paging(self):
        records = [row('a1', 'alpha'), row('a2', 'alpha')]
        self.desk.catalog.promote(catalog(records, group_cap=2))
        disabled = catalog(records, group_cap=2)
        disabled['policy']['selection']['pageable'] = False
        disabled['expected_epoch'] = 1
        self.desk.catalog.promote(disabled)
        with self.assertRaisesRegex(ContractError, 'PAGING_UNSUPPORTED'):
            self.desk.find(ask())

    def test_first_page_retry_is_idempotent_and_does_not_advance_ledger(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('b2', 'bravo')], group_cap=2)
        first = self.desk.find(ask())
        retry = self.desk.find(ask())
        self.assertEqual(retry['items'], first['items'])
        self.assertEqual(retry['paging']['next_cursor'], first['paging']['next_cursor'])
        self.assertEqual(retry['paging']['page'], 1)
        # 续页仍从第二页开始，重试没有偷吃掉一页。
        second = self.desk.find({**ask(), 'cursor': first['paging']['next_cursor']})
        self.assertEqual([i['key'] for i in second['items']], ['b1', 'b2'])

    def test_pageable_request_requires_work_order_id(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha')], group_cap=2)
        with self.assertRaisesRegex(ContractError, 'PAGING_REQUIRES_REQUEST_ID'):
            self.desk.find({k: v for k, v in ask().items() if k != 'request_id'})

    def test_removal_adjudication_identifies_catalog_withdrawal(self):
        self.publish_set([('a1', 'alpha'), ('a2', 'alpha'),
                          ('b1', 'bravo'), ('c1', 'charlie')], group_cap=2)
        cursor = self.desk.find(ask())['paging']['next_cursor']
        self.desk.catalog.promote({'expected_epoch': self.epoch,
                                   'remove': [{'key': 'b1', 'revision': 2}]})
        second = self.desk.find({**ask(), 'cursor': cursor})
        notice = next(n for n in second['paging']['withdrawn'] if n['key'] == 'b1')
        self.assertEqual(notice['reason'], 'WITHDRAWN_CATALOG_REMOVED')
        self.assertNotIn('b1', [i['key'] for i in second['items']])

    def test_score_floor_change_readjudicates_later_pages(self):
        records = [row('a1', 'alpha'), row('b1', 'bravo')]
        self.epoch = self.desk.catalog.promote(catalog(records, group_cap=2))['epoch']
        cursor = self.desk.find(ask(limit=1))['paging']['next_cursor']
        stricter = catalog(records, group_cap=2)
        stricter['policy']['selection']['floor'] = 5.0
        stricter['expected_epoch'] = self.epoch
        self.desk.catalog.promote(stricter)
        second = self.desk.find({**ask(limit=1), 'cursor': cursor})
        self.assertEqual(second['items'], [])
        self.assertTrue(any(w['reason'] == 'SCORE_BELOW_FLOOR' for w in second['paging']['withdrawn']))
        self.assertTrue(second['paging']['exhausted'])

    def test_all_remaining_withdrawn_terminates_without_dangling_cursor(self):
        records = [row('a1', 'alpha'), row('b1', 'bravo'), row('c1', 'charlie')]
        self.epoch = self.desk.catalog.promote(catalog(records, group_cap=2))['epoch']
        cursor = self.desk.find(ask(limit=1))['paging']['next_cursor']
        self.desk.catalog.promote({'expected_epoch': self.epoch, 'remove': [
            {'key': 'b1', 'revision': 2}, {'key': 'c1', 'revision': 2}]})
        second = self.desk.find({**ask(limit=1), 'cursor': cursor})
        self.assertEqual(second['paging']['returned'], 0)
        self.assertTrue(second['paging']['exhausted'])
        self.assertIsNone(second['paging']['next_cursor'])

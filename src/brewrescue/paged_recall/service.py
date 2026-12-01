"""连续清单与改判服务。

首页冻结整份有序合格名单与服务端页账；续页只对冻结名单做切片，
并在切片前用当前激活代际重新裁决每个尚未交付的候选：
失效项撤下、说明替换去向，分组名额在撤下后才释放，急单前插由系统
按剩余时限与空位裁决。

分组上限（group_cap）不在冻结时施加，而在逐页交付时累计：
冻结名单按规范序逐个放行，组内累计已交付数达到上限的候选转入溢出队列；
只有当同组已交付项在后续页被撤下、名额释放后，溢出候选才能补位。
"""
from dataclasses import replace

from ..model import Conflict, ContractError, Missing
from ..repair_mix.contracts import DisplayPolicy, render
from ..repair_mix.mix import marginal_detail
from ..repair_mix.service import freeze_manifest
from ..dispatch_window.service import available as visible_rows
from ..parts_recall.service import inspect_query
from ..technician_load.service import distribution, epoch_horizon
from ..connector_routes.service import assess
from .cursor import CursorError, open as open_cursor, seal
from .ledger import LedgerStore, PageLedger


def validate_pageable(policy):
    from ..repair_mix.service import validate_pageable as check
    return check(policy)


def _recheck_candidate(snapshot, request, key, journal):
    """用当前快照对单个候选重走可见性、召回、负载、履约与地板分裁决。"""
    eligible, denials = visible_rows(snapshot, request)
    row = eligible.get(key)
    if row is None:
        if snapshot.rows.get(key) is None:
            return None, {'reason': 'WITHDRAWN_CATALOG_REMOVED',
                          'detail': '条目已删除或撤回（停办/撤资质），当前代际不存在'}
        if snapshot.holds.get(key, {}).get('blocked'):
            return None, {'reason': 'LIVE_HOLD', 'detail': '实时冻结仍在生效'}
        return None, {'reason': 'ENTRY_NOT_VISIBLE',
                      'detail': f'当前不可见：{sorted(denials) or "区域/角色限制"}'}
    view = replace(snapshot, rows={key: row})
    hits, _ = inspect_query(view, request)
    hits = [hit for hit in hits if hit.key == key]
    if not hits:
        return None, {'reason': 'QUERY_NO_LONGER_MATCHES', 'detail': '修订后不再满足召回条件'}
    window = epoch_horizon(snapshot, request.at)
    traffic = journal.observations(snapshot.epoch, window['first_observation'], window['before'])
    _, scored, _ = distribution(snapshot, request, hits, traffic)
    checked, gates = assess(snapshot, request, scored, None)
    if not checked:
        reason = next(iter(gates), 'OPERATOR_GATE_DENIED')
        return None, {'reason': reason, 'detail': '履约/插接件复核未通过'}
    candidate = checked[0]
    # 负载变化可能把在线得分压到地板分以下，改判时按当前策略重新卡地板。
    floor = DisplayPolicy.load(snapshot.policy).floor
    if candidate.score <= 0 or candidate.score < floor:
        return None, {'reason': 'SCORE_BELOW_FLOOR',
                      'detail': f'当前得分 {round(candidate.score, 7)} 低于地板分 {floor}'}
    return candidate, None


def _is_urgent(candidate, at, rule):
    remaining = max(0, candidate.row['ends'] - at)
    return remaining <= rule.urgent_horizon, remaining


def open_page(desk, snapshot, ask, journal, base_output):
    """首页：冻结全序合格名单，落服务端页账，返回第一页与下一页游标。

    同一工单在同一激活代际、同一每页条数下重试时复用既有页账，
    与请求幂等键语义一致，不会产生第二份冻结名单。
    """
    if not ask.request_id:
        raise ContractError('PAGING_REQUIRES_REQUEST_ID')
    rule = validate_pageable(snapshot.policy)
    existing = desk.ledgers.find_binding(ask.request_id, snapshot.epoch, ask.limit)
    if existing is not None and existing.first_page:
        # 幂等重试：原样返回已冻结的首页，不推进页账、不重复改判。
        return existing.first_page
    if existing is not None:
        return _serve_page(desk, snapshot, ask, journal, existing, rule)
    frozen = freeze_manifest(snapshot, ask, None, base_output['_pipeline_candidates'])
    ledger = PageLedger.create(
        request_id=ask.request_id, epoch=snapshot.epoch, version=snapshot.version,
        page_size=ask.limit, at=ask.at, order=frozen['order'], overflow=frozen['overflow'],
        group_spending=frozen['group_spending'])
    desk.ledgers.save(ledger)
    return _serve_page(desk, snapshot, ask, journal, ledger, rule)


def _replacement_notice(ledger, entry):
    """撤下条目时说明替换去向。"""
    waiting = [item['key'] for item in ledger.overflow if item['group'] == entry['group']]
    if waiting:
        return {'mode': 'PENDING_REPLACEMENT', 'queued': waiting[:3],
                'detail': '名额撤下后释放，同组被分组上限挡住的候选将在后续页补位'}
    return {'mode': 'NO_REPLACEMENT', 'detail': '冻结名单中没有可补位的同组候选，名额释放'}


def _serve_page(desk, snapshot, ask, journal, ledger, rule):
    page_size = ledger.page_size
    recheck_request = replace(ask, cursor='')
    withdrawn_now, deferred, promotions, capped = [], [], [], []
    by_key = {}
    page_entries = []

    def recheck(entry):
        candidate, rejection = _recheck_candidate(snapshot, recheck_request, entry['key'], journal)
        if rejection is None:
            by_key[entry['key']] = candidate
        return candidate, rejection

    def mark_withdrawn(entry, rejection, *, released_slot, from_overflow=False):
        notice = {'key': entry['key'], **rejection, 'group': entry['group'],
                  'overflow': from_overflow,
                  'replacement': _replacement_notice(ledger, entry)}
        ledger.withdrawn[entry['key']] = notice
        withdrawn_now.append(notice)
        if released_slot:
            # 只有曾计入分组名额的已交付项被撤下才释放名额。
            ledger.group_spending[entry['group']] = max(
                0, ledger.group_spending.get(entry['group'], 0) - 1)

    # 阶段 0：对已交付项重新改判。后续页发现停办/撤资质/负载恶化时，
    # 撤下旧名单中的失效项并释放其分组名额，替换者从溢出队列补位。
    order_index = {item['key']: item for item in ledger.order}
    for key in list(ledger.delivered):
        if key in ledger.withdrawn or key not in order_index:
            continue
        _, rejection = recheck(order_index[key])
        if rejection is not None:
            mark_withdrawn(order_index[key], rejection, released_slot=True)

    # 阶段 1：冻结名单按规范序推进，先改判、再施加跨页累计的分组上限。
    while len(page_entries) < page_size and ledger.next_index < len(ledger.order):
        entry = ledger.order[ledger.next_index]
        ledger.next_index += 1
        if entry['key'] in ledger.delivered or entry['key'] in ledger.withdrawn:
            continue
        candidate, rejection = recheck(entry)
        if rejection is not None:
            # 尚未占用名额，撤下不释放名额，但保住的配额让后续同组候选仍可入选。
            mark_withdrawn(entry, rejection, released_slot=False)
            continue
        if ledger.group_spending.get(entry['group'], 0) >= rule.group_cap:
            ledger.overflow.append(entry)
            urgent, remaining = _is_urgent(candidate, ask.at, rule)
            deferred.append({'key': entry['key'], 'group': entry['group'],
                             'reason': 'GROUP_SLOT_NOT_RELEASED', 'remaining_seconds': remaining,
                             'urgent': urgent})
            continue
        page_entries.append(entry)
        ledger.group_spending[entry['group']] = ledger.group_spending.get(entry['group'], 0) + 1

    # 阶段 2：本页仍有空位时处理溢出队列。名额已由撤下释放；急单按剩余
    # 时限裁决前插，普通补位保持冻结顺序，任何候选都不会被挤掉。
    if len(page_entries) < page_size and ledger.overflow:
        remaining_overflow = []
        promotable, blocked = [], []
        for entry in ledger.overflow:
            if entry['key'] in ledger.withdrawn:
                continue
            candidate, rejection = recheck(entry)
            if rejection is not None:
                mark_withdrawn(entry, rejection, released_slot=False, from_overflow=True)
                continue
            urgent, remaining = _is_urgent(candidate, ask.at, rule)
            if ledger.group_spending.get(entry['group'], 0) >= rule.group_cap:
                blocked.append((entry, candidate, urgent, remaining))
                continue
            promotable.append((entry, candidate, urgent, remaining))
        # 急单优先前插，其余按冻结顺序补位，均只占用已释放的空位。
        promotable.sort(key=lambda triple: (not triple[2], ledger.overflow.index(triple[0])))
        for entry, candidate, urgent, remaining in promotable:
            if len(page_entries) >= page_size:
                remaining_overflow.append(entry)
                continue
            page_entries.append(entry)
            ledger.group_spending[entry['group']] = ledger.group_spending.get(entry['group'], 0) + 1
            if urgent:
                promotions.append({'key': entry['key'], 'group': entry['group'],
                                   'reason': 'URGENT_ARRIVAL_COMMITMENT',
                                   'remaining_seconds': remaining})
        for entry, candidate, urgent, remaining in blocked:
            remaining_overflow.append(entry)
            deferred.append({'key': entry['key'], 'group': entry['group'],
                             'reason': 'GROUP_SLOT_NOT_RELEASED', 'remaining_seconds': remaining,
                             'urgent': urgent})
        ledger.overflow = remaining_overflow

    # 阶段 3：冻结名单走完且溢出项无空位可补时，连续清单终结；
    # 仍被分组上限挡住的候选登记为整批排除，不再产生空页。
    order_done = ledger.next_index >= len(ledger.order)
    if order_done:
        stuck = []
        for entry in ledger.overflow:
            if ledger.group_spending.get(entry['group'], 0) >= rule.group_cap:
                stuck.append(entry)
                capped.append({'key': entry['key'], 'group': entry['group'],
                               'reason': 'GROUP_CAP_EXHAUSTED_ACROSS_PAGES'})
        ledger.overflow = [entry for entry in ledger.overflow if entry not in stuck]

    # 渲染本页并登记交付，已交付键不再出现（无重）；冻结∪溢出覆盖全部合格候选（无漏）。
    picks = []
    rendered = []
    promoted_keys = {item['key'] for item in promotions}
    for entry in page_entries:
        candidate = by_key[entry['key']]
        view_item = render(candidate) | marginal_detail(candidate, picks, ask.at, rule)
        if entry['key'] in promoted_keys:
            view_item['page_note'] = 'URGENT_ARRIVAL_COMMITMENT'
        rendered.append(view_item)
        picks.append(candidate)
        if entry['key'] not in ledger.delivered:
            ledger.delivered.append(entry['key'])

    ledger.pages_served += 1
    ledger.deferred.extend(deferred)

    exhausted = order_done and not ledger.overflow
    cursor = None
    if not exhausted:
        cursor = seal({'ledger': ledger.ledger_id, 'request_id': ledger.request_id,
                       'epoch': ledger.epoch, 'page_size': ledger.page_size,
                       'next_index': ledger.next_index}, desk.page_secret)

    page_block = {
        'page': ledger.pages_served, 'page_size': page_size,
        'returned': len(rendered), 'next_cursor': cursor, 'exhausted': exhausted,
        'bound': {'request_id': ledger.request_id, 'epoch': ledger.epoch,
                  'version': ledger.version, 'page_size': page_size},
        'withdrawn': withdrawn_now,
        'withdrawn_total': len(ledger.withdrawn),
        'promotions': promotions,
        'deferred': deferred,
        'capped': capped,
        'delivered_keys': list(ledger.delivered),
        'group_spending': dict(ledger.group_spending),
        'eligible_delivered': len(ledger.delivered),
    }
    response = {'items': rendered, 'paging': page_block,
                're_adjudication': {'withdrawn': list(ledger.withdrawn.values()),
                                    'deferred': ledger.deferred,
                                    'capped': capped}}
    if ledger.pages_served == 1:
        # 冻结首页快照，使同一工单的首页重试返回逐字节一致的结果。
        ledger.first_page = response
    desk.ledgers.save(ledger)
    return response


def turn_page(desk, ask, journal):
    """续页：校验工单与每页条数绑定，游标锚定冻结名单，再按当前代际改判。"""
    try:
        token = open_cursor(ask.cursor, desk.page_secret)
    except CursorError as issue:
        raise ContractError(str(issue)) from None
    ledger = desk.ledgers.load(token['ledger'])
    if ledger is None:
        raise Missing('PAGE_LEDGER_NOT_FOUND')
    if not ask.request_id or token['request_id'] != ask.request_id:
        raise Conflict('PAGE_CURSOR_REQUEST_MISMATCH')
    if token['page_size'] != ask.limit or ledger.page_size != ask.limit:
        raise Conflict('PAGE_SIZE_MISMATCH')
    if token['next_index'] != ledger.next_index:
        raise Conflict('PAGE_CURSOR_OUT_OF_ORDER')
    if token['epoch'] != ledger.epoch:
        raise Conflict('PAGE_CURSOR_LEDGER_MISMATCH')
    # 激活代际前进不报错：冻结名单保持原序，改判用当前快照吸收停办/撤资质/负载变化。
    snapshot = desk.catalog.read()
    rule = validate_pageable(snapshot.policy)
    page = _serve_page(desk, snapshot, ask, journal, ledger, rule)
    page['paging']['current_epoch'] = snapshot.epoch
    page['paging']['current_version'] = snapshot.version
    page['paging']['generation_drifted'] = snapshot.epoch != ledger.epoch
    return page

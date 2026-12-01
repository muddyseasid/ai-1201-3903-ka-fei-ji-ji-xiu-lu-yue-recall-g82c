from ..model import ContractError
from .contracts import DisplayPolicy, canonical_order, demand_limit, surviving
from .mix import configure, decide


def validate(policy):
    return configure(DisplayPolicy.load(policy))


def validate_pageable(policy):
    rule = configure(DisplayPolicy.load(policy))
    if not rule.pageable:
        raise ContractError('PAGING_UNSUPPORTED')
    return rule


def choose(snapshot, request, cohort, candidates):
    plan = DisplayPolicy.load(snapshot.policy)
    policy = configure(plan)
    eligible = surviving(candidates, plan)
    limit = demand_limit(request, plan)
    if request.cursor and not getattr(policy, 'pageable', False):
        raise ContractError('PAGING_UNSUPPORTED')
    out = decide(snapshot, request, cohort, eligible, limit, policy)
    out['below_floor'] = len(candidates)-len(eligible)
    out.setdefault('status', 'ready' if out['items'] else 'no_match')
    return out


def choose_with_metrics(snapshot, request, cohort, candidates):
    from .contracts import selection_metrics
    decision = choose(snapshot, request, cohort, candidates)
    groups = selection_metrics(surviving(candidates, DisplayPolicy.load(snapshot.policy)), decision['items'])
    return decision | {'selection_metrics': groups}


def freeze_manifest(snapshot, request, cohort, candidates):
    """冻结整张有序合格名单（不施加分组上限），供跨页连续切片。

    分组上限在翻页交付时才逐组累计，因此这里必须保留全部合格候选的
    规范序；分页服务负责在名额释放后让被挡住的候选在后续页补位。
    """
    plan = DisplayPolicy.load(snapshot.policy)
    rule = validate_pageable(snapshot.policy)
    eligible = surviving(candidates, plan)
    limit = demand_limit(request, plan)
    ordered = canonical_order(eligible)
    rows = {hit.key: hit.row for hit in eligible}
    order = [{'key': hit.key, 'revision': rows[hit.key]['revision'],
              'group': rows[hit.key]['group']} for hit in ordered]
    return {
        'order': order,
        'overflow': [],
        'group_spending': {},
        'limit': limit,
        'below_floor': len(candidates) - len(eligible),
        'rule': rule,
        'plan': plan,
    }

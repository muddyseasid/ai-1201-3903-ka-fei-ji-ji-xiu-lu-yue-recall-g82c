from dataclasses import dataclass
from heapq import heappop, heappush

from ..model import identifier, integer, mapping, sequence, strings
from .contracts import ItemAssessment


@dataclass(frozen=True)
class PartRoute:
    available_adapters: dict
    max_stops: int
    max_travel: int


def settings(body):
    graph = {}
    for proof in sequence(body.get('adapter_routes',[]),'adapter rules',100):
        info = mapping(proof,'adapter rule')
        supply = identifier(info.get('source'),'connector source')
        plug = identifier(info.get('target'),'connector end')
        minutes = integer(info.get('minutes'),'installation time',1,180)
        feature = identifier(info.get('adapter'),'adapter stock key')
        graph.setdefault(supply,[]).append((plug,minutes,feature))
    return PartRoute(graph,integer(body.get('max_stops',3),'max adapter stops',0,6),
                     integer(body.get('max_travel',90),'max travel',1,720))


def route_to_device(available, desired, permit, selection):
    first = [(0,0,source,()) for source in available]
    pending = []
    for edge in first:
        heappush(pending,edge)
    best = {}
    while pending:
        minutes, stops, node, adapters = heappop(pending)
        key = (node,stops,frozenset(adapters))
        if minutes >= best.get(key,float('inf')):
            continue
        best[key] = minutes
        if node == desired:
            return minutes, adapters
        if stops == selection.max_stops:
            continue
        for dest, weight, adaptor in selection.available_adapters.get(node,()):
            if adaptor in permit and adaptor not in adapters:
                heappush(pending,(minutes+weight,stops+1,dest,adapters+(adaptor,)))
    return None


def technician_certified(attributes, request, lifetime):
    required = request.facets.get('certification')
    if not required:
        return True
    credential = sequence(attributes.get('credentials',[]),'field credentials',40)
    decisions = []
    for raw in credential:
        entry = mapping(raw,'field credential')
        if entry.get('kind') != required:
            continue
        begin = integer(entry.get('valid_from'),'issue date')
        end = integer(entry.get('expires'),'renewal date')
        if begin<=request.at and request.at+60*lifetime<end:
            issuer = identifier(entry.get('issuer'),'credential issuer')
            decisions.append((begin,issuer,entry.get('revoked') is True))
    if not decisions:
        return False
    at_latest = max(item[0] for item in decisions)
    valid = [validity for start,_,validity in decisions if start==at_latest]
    return not any(valid)


def responder_path(notes, deadline, stage):
    if 'total_minutes' not in notes:
        return {'arrival_slack':deadline-stage,'dispatch_mode':'verify_at_desk'}
    slack = deadline-notes['total_minutes']
    adaptations = notes['adapter_count']
    if adaptations==0:
        escalation = 'send_direct'
    elif slack<15:
        escalation = 'preassemble_before_departure'
    else:
        escalation = 'carry_prechecked_adapters'
    return {'arrival_slack':slack,'dispatch_mode':escalation,'includes_installation':True}


def requested_deadline(facets, system_maximum):
    declared = facets.get('downtime_minutes')
    if declared is None:
        return system_maximum
    if not declared.isdecimal() or len(declared)>4:
        return 0
    return min(system_maximum,int(declared))


def spare_limit(config, witness):
    boxes = sequence(config.get('warehouse_holds',[]),'warehouse holds',40)
    checks = set(witness)
    blocked = set()
    for item in boxes:
        carrier = mapping(item,'warehouse hold')
        if carrier.get('pickable') is False and carrier.get('stock') in checks:
            blocked.add(carrier['stock'])
    return blocked


def check(row, request, rule, route):
    specification = row['attributes']
    required = request.facets.get('connector')
    travel = integer(specification.get('arrival_minutes',0),'travel time',0,720)
    deadline = requested_deadline(request.facets,rule.max_travel)
    if not deadline:
        return ItemAssessment.refuse('INVALID_DOWNTIME_LIMIT')
    if travel > deadline:
        return ItemAssessment.refuse('ARRIVAL_OUTSIDE_SERVICE_LEVEL')
    note = {'arrival_minutes':travel}
    if required:
        actual = strings(specification.get('connectors',[]),'available connectors',20)
        consumables = set(strings(specification.get('spare_adapters',[]),'spare adapters',30))
        match = route_to_device(actual,required,consumables-spare_limit(specification,consumables),rule)
        if match is None:
            return ItemAssessment.refuse('CONNECTOR_PATH_UNAVAILABLE')
        extra, parts = match
        if travel+extra>deadline:
            return ItemAssessment.refuse('REPAIR_EXCEEDS_WINDOW')
        travel += extra
        note.update(adapter_count=len(parts), compatible_connector=required, total_minutes=travel)
    if not technician_certified(specification,request,travel):
        return ItemAssessment.refuse('TECHNICIAN_CREDENTIAL_UNAVAILABLE')
    note.update(responder_path(note,deadline,travel))
    return ItemAssessment(1.1-.4*travel/deadline,note)

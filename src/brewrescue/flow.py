from collections import Counter
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path

from .model import Candidate, Conflict, Missing, Request, identifier, integer
from .repair_releases.service import Catalog
from .parts_recall.service import compile_index, inspect_query
from .technician_load.service import distribution, epoch_horizon, validate as signal_rules
from .dispatch_window.service import available, validate as validate_audience
from .repair_mix.service import choose_with_metrics, validate as validate_panel
from .visit_register.contracts import RunKey, rolling_funnel
from .visit_register.service import Receipts
from .connector_routes.service import assess, validate as validate_operation
from .paged_recall.cursor import load_secret
from .paged_recall.ledger import LedgerStore
from .paged_recall.service import open_page, turn_page


def prepared(records, policy, base, changed):
    validate_audience(policy)
    validate_panel(policy)
    validate_operation(policy)
    signal_rules(policy)
    return compile_index(records,policy,base,changed)


def coordinates(book):
    return dict(version=book.version,epoch=book.epoch,digest=book.digest)


def produce(snapshot, ask, journal):
    inspection, excluded = available(snapshot,ask)
    view = replace(snapshot,rows=inspection)
    results, evidence = inspect_query(view,ask)
    window = epoch_horizon(view,ask.at)
    traffic = journal.observations(view.epoch,window['first_observation'],window['before'])
    lane, scorecard, descriptions = distribution(view,ask,results,traffic)
    plan, gates = assess(view,ask,scorecard,lane)
    reasons = dict(Counter(excluded)+Counter(gates))
    output = choose_with_metrics(view,ask,lane,plan)
    output['route'] = lane.lane
    output['observation_window'] = window
    output.update(digest=view.digest,search=evidence,at=ask.at,filtered=reasons,recalled=len(results),
                  signals=asdict(descriptions),experiment=lane.experiment,bucket=lane.bucket,route_reason=lane.reason)
    # 分页冻结需要全链路通过后的候选池（地板分在 freeze_manifest 内再裁决一次）。
    output['_pipeline_candidates'] = plan
    return output


class Desk:
    def __init__(self, folder):
        self.home = Path(folder)
        self.catalog = Catalog(self.home/'editions.db',prepared)
        self.receipts = Receipts(self.home/'receipts.db')
        self.ledgers = LedgerStore(self.home)
        self.page_secret = load_secret(self.home)

    def status(self):
        state = coordinates(self.catalog.read())
        state['status'] = 'ok'
        return state

    def activity(self):
        head = self.status()
        picked = head['epoch']
        evidence = self.receipts.summary(picked)
        versions = self.catalog.release_info(head['version'])
        return {'head':head,'observations':evidence,'generation':versions,
                'history':self.catalog.history(),'recent':self.receipts.timeline(picked,0,20)}

    def find(self, instruction):
        mesh = Request.parse(instruction)
        if mesh.cursor:
            # 续页：游标绑定工单、每页条数与原激活代际，不新建决定回执。
            return turn_page(self, mesh, self.receipts)
        for _ in (0,1,2):
            view = self.catalog.read()
            receipt = RunKey.build(mesh,view)
            # 分页首页的幂等由服务端页账负责，不走普通决定回执的 replay。
            answer = None if mesh.pageable else self.receipts.replay(receipt)
            if answer is None:
                answer = produce(view,mesh,self.receipts)
                if self.catalog.read().epoch != view.epoch:
                    continue
                pipeline = answer.pop('_pipeline_candidates')
                if mesh.pageable:
                    # 分页首页先冻结页账，再持久化不含内部候选对象的回执。
                    paged = open_page(self, view, mesh, self.receipts,
                                      {**answer, '_pipeline_candidates': pipeline})
                    if mesh.request_id:
                        self.receipts.save(receipt, answer['route'], answer)
                    paged.update(run=receipt.request_id, epoch=view.epoch, version=view.version)
                    answer = paged
                elif mesh.request_id:
                    answer = self.receipts.save(receipt,answer['route'],answer)
            if self.catalog.read().epoch == view.epoch:
                return answer
        raise Conflict('CATALOG_MOVED_DURING_REQUEST')

    def funnel(self, request):
        latest = self.catalog.read()
        timestamp = integer(request.get('at'),'report cutoff')
        active = integer(request.get('epoch',latest.epoch),'activation')
        return {'epoch':active,'at':timestamp,'windows':rolling_funnel(self.receipts,active,timestamp)}

    def citation(self, instruction):
        segment = Request.parse(instruction)
        publication = self.catalog.read()
        if integer(instruction.get('version'),'citation release',1) != publication.version:
            raise Conflict('CITATION_GENERATION_EXPIRED')
        documents, _ = available(publication,segment)
        entry = identifier(instruction.get('document'),'citation document')
        resource = documents.get(entry)
        expected = integer(instruction.get('revision'),'citation revision',1)
        if resource is None or resource['revision'] != expected:
            raise Missing('NO_CURRENT_CITATION')
        checked, _ = assess(publication,segment,[Candidate(entry,resource,1)],None)
        if not checked:
            raise Missing('NO_CURRENT_CITATION')
        article = resource['body']
        start = integer(instruction.get('start'),'start',0,len(article))
        stop = integer(instruction.get('end'),'end',start+1,len(article))
        if self.catalog.read().epoch != publication.epoch:
            raise Conflict('CATALOG_MOVED_DURING_REQUEST')
        return dict(version=publication.version,document=entry,revision=expected,quote=article[start:stop])

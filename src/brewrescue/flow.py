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
    return output


class Desk:
    def __init__(self, folder):
        self.catalog = Catalog(Path(folder,'editions.db'),prepared)
        self.receipts = Receipts(Path(folder,'receipts.db'))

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
        for _ in (0,1,2):
            view = self.catalog.read()
            receipt = RunKey.build(mesh,view)
            answer = self.receipts.replay(receipt)
            if answer is None:
                answer = produce(view,mesh,self.receipts)
                if self.catalog.read().epoch != view.epoch:
                    continue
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

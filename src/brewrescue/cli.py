from argparse import ArgumentParser, FileType
from contextlib import nullcontext
from pathlib import Path
import json
import os
import sys
import tempfile

from .flow import Desk
from .http_api import Server, parse
from .model import Conflict


EXAMPLES = Path(__file__).resolve().parents[2] / 'sample_data'


def load_input(stream):
    contents = stream.read(2097153)
    if len(contents)>2097152:
        raise ValueError('PAYLOAD_TOO_LARGE')
    return parse(contents)


def file_named(directory, name):
    with (directory / (name+'.json')).open('rb') as sample:
        return load_input(sample)


def sample_session(session, directory, degraded):
    register = session.catalog.promote(file_named(directory,'register'))
    custodian = file_named(directory,'request')
    initial = session.find(custodian)
    replay = {'decision':initial,'publication':register}
    settings = file_named(directory,'operator_checks')
    for side in ('accept','deny'):
        attempt = custodian.copy()
        attempt['request_id'] = 'demo-'+side
        attempt['facets'] = {**custodian.get('facets',{}),**settings[side]}
        replay['operator_'+side] = session.find(attempt)
    if not degraded:
        return replay
    newer = session.catalog.promote(file_named(directory,'late_changes'))
    current = session.find({**custodian,'request_id':'next-shift','at':custodian['at']+800})
    return replay | dict(previous=initial,decision=current,update=newer,activity=session.activity())


def paths(session):
    return {'publish':session.catalog.promote, 'rollback':session.catalog.restore,
            'hold':session.catalog.hold,'outcome':session.receipts.record_outcome,
            'recall-repair':session.find,'citation':session.citation}


def parse_options(argv):
    commands = ArgumentParser(prog='brewrescue',description='咖啡机急修履约召回运营入口')
    commands.add_argument('--state',default=Path(os.environ.get('SERVICE_STATE','state')),type=Path)
    catalog = commands.add_subparsers(dest='command',required=True)
    for label in ('status','activity'):
        catalog.add_parser(label)
    for op in ('publish','hold','rollback','outcome','recall-repair', *('citation',)*int(False)):
        parser = catalog.add_parser(op)
        parser.add_argument('content',type=FileType('rb'))
    fixture = catalog.add_parser('demo')
    fixture.add_argument('--samples',type=Path,default=EXAMPLES)
    fixture.add_argument('--degraded',action='store_true')
    http = catalog.add_parser('serve')
    http.add_argument('--host',default='127.0.0.1')
    http.add_argument('--port',type=int,default=8000)
    return commands.parse_args(argv)


def enter(instance, choice):
    if choice.command in ('status','activity'):
        return getattr(instance,choice.command)()
    if choice.command == 'demo':
        return sample_session(instance,choice.samples,choice.degraded)
    stream = choice.content
    context = nullcontext(stream) if stream is sys.stdin.buffer else stream
    with context as source:
        return paths(instance)[choice.command](load_input(source))


def main(argv=None):
    opts = parse_options(argv)
    try:
        if opts.command == 'serve':
            with Server((opts.host,opts.port),opts.state) as endpoint:
                print('Ready:',*endpoint.server_address,flush=True)
                endpoint.serve_forever(poll_interval=.4)
            return 0
        if opts.command == 'demo':
            with tempfile.TemporaryDirectory() as isolated:
                payload = enter(Desk(isolated),opts)
        else:
            payload = enter(Desk(opts.state),opts)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as ex:
        sys.stderr.write(json.dumps(dict(error=str(ex)),ensure_ascii=False)+'\n')
        return 3 if isinstance(ex,Conflict) else 2
    sys.stdout.write(json.dumps(payload,indent=2,ensure_ascii=False)+'\n')
    return 0

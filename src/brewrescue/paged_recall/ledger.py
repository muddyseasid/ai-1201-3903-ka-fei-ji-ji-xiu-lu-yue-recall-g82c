"""服务端页账：冻结连续清单，并在翻页间累计分组名额与改判记录。

页账与激活代际、工单和每页条数绑定，持久化在状态目录中，
进程重启或服务换班后仍可凭原游标继续翻页。
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from ..model import encoded


@dataclass
class PageLedger:
    ledger_id: str
    request_id: str
    epoch: int
    version: int
    page_size: int
    at: int
    order: list = field(default_factory=list)          # 冻结的有序合格名单 [{key,revision,group}]
    overflow: list = field(default_factory=list)       # 分组上限挡住的候选，撤下释放名额后补位
    delivered: list = field(default_factory=list)      # 已在过往页交付的 key（无重）
    withdrawn: dict = field(default_factory=dict)      # key -> 撤下说明
    deferred: list = field(default_factory=list)       # 急单前插裁决的推迟记录
    group_spending: dict = field(default_factory=dict)  # 分组上限跨页累计
    pages_served: int = 0
    next_index: int = 0
    first_page: dict = field(default_factory=dict)  # 首页快照，供幂等重试原样返回

    @classmethod
    def create(cls, request_id, epoch, version, page_size, at, order, overflow, group_spending):
        return cls(ledger_id=uuid4().hex, request_id=request_id, epoch=epoch, version=version,
                   page_size=page_size, at=at, order=order, overflow=overflow,
                   group_spending=dict(group_spending))

    def to_json(self):
        return asdict(self)

    @classmethod
    def from_json(cls, data):
        return cls(**data)


class LedgerStore:
    def __init__(self, folder):
        self.path = Path(folder, 'page_ledgers.json')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = self.path.with_suffix('.mutex')

    @contextmanager
    def update(self, write=False):
        with self.lock.open('a') as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX if write else fcntl.LOCK_SH)
            content = json.loads(self.path.read_bytes()) if self.path.exists() else {'ledgers': {}}
            yield content
            if write:
                self.flush(content)

    def flush(self, data):
        staged = None
        try:
            with NamedTemporaryFile(mode='wb', dir=self.path.parent, delete=False) as outgoing:
                staged = Path(outgoing.name)
                outgoing.write(encoded(data).encode())
                outgoing.flush()
                os.fsync(outgoing.fileno())
            staged.replace(self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def load(self, ledger_id):
        with self.update() as content:
            raw = content['ledgers'].get(ledger_id)
        if raw is None:
            return None
        return PageLedger.from_json(raw)

    def find_binding(self, request_id, epoch, page_size):
        """按工单/代际/每页条数定位既有页账，保证分页首页幂等重试。"""
        with self.update() as content:
            for raw in content['ledgers'].values():
                if (raw['request_id'] == request_id and raw['epoch'] == epoch
                        and raw['page_size'] == page_size):
                    return PageLedger.from_json(raw)
        return None

    def save(self, ledger):
        with self.update(write=True) as content:
            content['ledgers'][ledger.ledger_id] = ledger.to_json()
        return ledger

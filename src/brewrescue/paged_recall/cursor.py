"""不透明分页游标：只携带定位与绑定信息，名单本体保存在服务端页账。

游标不承载候选数据，因此停办、撤资质或负载变化后的改判在服务端完成；
游标用 HMAC 封口，任何对工单、每页条数或激活代际的篡改都会被拒绝。
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
import hashlib
import hmac
import json
from pathlib import Path

from ..model import ContractError, encoded


class CursorError(ContractError):
    pass


def load_secret(folder):
    """页账密钥随状态目录持久化，进程重启后旧游标仍可验封。"""
    path = Path(folder, 'page_cursor.secret')
    if path.exists():
        secret = path.read_bytes()
        if len(secret) >= 32:
            return secret
    secret = hashlib.sha256(encoded({'page-secret': str(path), 'salt': path.stat().st_ctime if path.exists() else 0,
                                    'noise': Path(folder).stat().st_ino}).encode()).digest()
    path.write_bytes(secret)
    return secret


def seal(payload, secret):
    body = urlsafe_b64encode(encoded(payload).encode()).decode().rstrip('=')
    tag = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    return f'{body}.{tag}'


def open(token, secret):
    if not isinstance(token, str) or token.count('.') != 1:
        raise CursorError('INVALID_PAGE_CURSOR')
    body, tag = token.split('.')
    expected = hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(tag, expected):
        raise CursorError('PAGE_CURSOR_TAMPERED')
    padded = body + '=' * (-len(body) % 4)
    try:
        payload = json.loads(urlsafe_b64decode(padded.encode()).decode())
    except (ValueError, UnicodeError):
        raise CursorError('INVALID_PAGE_CURSOR') from None
    required = {'ledger', 'request_id', 'epoch', 'page_size', 'next_index'}
    if not isinstance(payload, dict) or not required <= set(payload):
        raise CursorError('INVALID_PAGE_CURSOR')
    return payload

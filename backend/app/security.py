import hashlib
import hmac
import os
from pathlib import Path
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import select
from .db import User, Record, live_record

ROLES = ('admin', 'leader', 'member')
_DUMMY_TIMING_GUARD_CACHE: dict[int, str] = {}


def _scrypt_n() -> int:
    # 仅在测试夹具显式启用 ACQUISITION_TEST_FAST_SCRYPT=1 时降低 N 参数以加速单测；
    # 生产环境始终使用标准参数 n=16384。
    if os.environ.get('ACQUISITION_TEST_FAST_SCRYPT') == '1':
        return 1024
    return 16384


def password_hash(password, *, default_admin=False):
    if (len(password) < 10 and not (default_admin and password == "admin")) or len(password) > 256:
        raise HTTPException(422, '密码长度应为10至256位')
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_scrypt_n(), r=8, p=1)
    return salt.hex() + ':' + digest.hex()


def password_ok(password, stored):
    if len(password) > 256:
        return False
    salt, expected = stored.split(':')
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=_scrypt_n(), r=8, p=1).hex()
    return hmac.compare_digest(actual, expected)


def dummy_timing_guard_hash() -> str:
    """进程级缓存定时侧信道占位哈希，避免每次 create_app() 重复计算 scrypt。"""
    n = _scrypt_n()
    cached = _DUMMY_TIMING_GUARD_CACHE.get(n)
    if cached is None:
        cached = password_hash('Dummy-Timing-Guard-999!')
        _DUMMY_TIMING_GUARD_CACHE[n] = cached
    return cached


def public_user(u):
    return {'id': u.id, 'username': u.username, 'name': u.name, 'role': u.role, 'team_id': u.team_id, 'ip_ids': u.ip_ids, 'active': u.active}


def admin_only(user):
    if user.role != 'admin':
        raise HTTPException(403, '仅管理员可以操作系统设置和用户管理')


def approver(user):
    if user.role not in ('admin', 'leader'):
        raise HTTPException(403, '仅管理员或团队长可以批准')


def active_ip(row):
    return live_record(row, 'ips') and not row.payload.get('archived_at')


def can_ip(db, user, ip_id):
    memo = db.info.get('_perm_memo')
    if memo is not None:
        mkey = (user.id, ip_id)
        if mkey in memo['ip']:
            return memo['ip'][mkey]
    ip = db.get(Record, ip_id)
    if not active_ip(ip):
        result = False
    elif user.role == 'admin':
        result = True
    elif ip.id in (user.ip_ids or []):
        result = True
    elif user.role != 'leader' or not user.team_id:
        result = False
    else:
        if memo is not None and ('team_member_ips', user.team_id) in memo['ip']:
            member_ips = memo['ip'][('team_member_ips', user.team_id)]
        else:
            members = db.scalars(select(User).where(User.role == 'member', User.team_id == user.team_id, User.active.is_(True)))
            member_ips = {mid for member in members for mid in (member.ip_ids or [])}
            if memo is not None:
                memo['ip'][('team_member_ips', user.team_id)] = member_ips
        result = ip.id in member_ips
    if memo is not None:
        memo['ip'][(user.id, ip_id)] = result
    return result


def require_ip(db, user, ip_id):
    if not ip_id or not can_ip(db, user, ip_id):
        raise HTTPException(403, '没有此IP的访问权限')


def sharing_key(leader_id):
    return 'data-sharing-' + leader_id


def can_access_owner(db, user, owner_id, *, write=False):
    if user.role == 'admin' or owner_id == user.id:
        return True
    if not owner_id or not user.team_id:
        return False
    memo = db.info.get('_perm_memo')
    if memo is not None:
        mkey = (user.id, owner_id, bool(write))
        if mkey in memo['owner']:
            return memo['owner'][mkey]
    owner = db.get(User, owner_id)
    if not owner or owner.team_id != user.team_id:
        result = False
    elif user.role == 'leader':
        result = owner.role == 'member'
    elif write or user.role != 'member' or owner.role != 'leader' or not owner.active:
        result = False
    else:
        grant = db.get(Record, sharing_key(owner_id))
        result = bool(
            grant and grant.payload.get('team_id') == user.team_id
            and user.id in grant.payload.get('member_ids', [])
        )
    if memo is not None:
        memo['owner'][(user.id, owner_id, bool(write))] = result
    return result


def can_record(db, user, row, *, write=False):
    if row.payload.get('deleted_at'):
        return False
    if row.kind == 'import_batch':
        return user.role == 'admin' or row.owner_id == user.id
    if row.ip_id and not can_ip(db, user, row.ip_id):
        return False
    return can_access_owner(db, user, row.owner_id, write=write)


def require_record(db, user, row, *, write=False):
    if not can_record(db, user, row, write=write):
        raise HTTPException(403, '没有此记录的操作权限' if write else '没有此记录的访问权限')


class SecretStore:
    def __init__(self, directory: Path):
        path = directory / 'master.key'
        if not path.exists():
            tmp_path = directory / f'.master.key.{os.getpid()}.{os.urandom(6).hex()}.tmp'
            try:
                fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(Fernet.generate_key())
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(tmp_path, path)
                except FileExistsError:
                    pass
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.cipher = Fernet(path.read_bytes().strip())

    def encrypt(self, value):
        return self.cipher.encrypt(value.encode()).decode()

    def decrypt(self, value):
        return self.cipher.decrypt(value.encode()).decode() if value else ''

import hashlib
import hmac
import os
from pathlib import Path
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import select
from .db import User, Record, live_record

ROLES = ('admin', 'leader', 'member')


def password_hash(password, *, default_admin=False):
    if (len(password) < 10 and not (default_admin and password == "admin")) or len(password) > 256:
        raise HTTPException(422, '密码长度应为10至256位')
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)
    return salt.hex() + ':' + digest.hex()


def password_ok(password, stored):
    if len(password) > 256:
        return False
    salt, expected = stored.split(':')
    actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return hmac.compare_digest(actual, expected)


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
    ip = db.get(Record, ip_id)
    if not active_ip(ip):
        return False
    if user.role == 'admin':
        return True
    if ip.id in (user.ip_ids or []):
        return True
    if user.role != 'leader' or not user.team_id:
        return False
    members = db.scalars(select(User).where(User.role == 'member', User.team_id == user.team_id, User.active.is_(True)))
    return any(ip.id in (member.ip_ids or []) for member in members)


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
    owner = db.get(User, owner_id)
    if not owner or owner.team_id != user.team_id:
        return False
    if user.role == 'leader':
        return owner.role == 'member'
    if write or user.role != 'member' or owner.role != 'leader' or not owner.active:
        return False
    grant = db.get(Record, sharing_key(owner_id))
    return bool(grant and grant.payload.get('team_id') == user.team_id
                and user.id in grant.payload.get('member_ids', []))


def can_record(db, user, row, *, write=False):
    if row.payload.get('deleted_at'):
        return False
    if row.kind == 'import_batch':
        return user.role == 'admin' or row.owner_id == user.id
    if row.ip_id and not active_ip(db.get(Record, row.ip_id)):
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

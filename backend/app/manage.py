"""Local administrator recovery and consistent database backups."""
import argparse
from datetime import datetime
import getpass
import json
import os
from pathlib import Path
import shutil
import sqlite3
from sqlalchemy import select
from .db import User, LoginSession, Record, now
from .security import password_hash


def reset_password(app, username, password):
    with app.state.Session() as db:
        db.connection().exec_driver_sql('BEGIN IMMEDIATE')
        user = db.scalar(select(User).where(User.username == username))
        if not user or user.role != 'admin' or not user.active:
            raise ValueError('只能恢复已有且有效的管理员账号')
        user.password_hash = password_hash(password)
        user.failures = 0
        user.locked_until = None
        for sess in db.scalars(select(LoginSession).where(LoginSession.user_id == user.id)):
            db.delete(sess)
        db.add(Record(kind='audit', owner_id=user.id, payload={'actor': '本机管理员恢复命令', 'action': '重置管理员密码并撤销会话', 'object_id': user.id}))
        db.commit()


def backup(app, destination):
    source = app.state.data_dir.resolve()
    target = Path(destination).resolve()
    if target.exists() or source in target.parents or target == source:
        raise ValueError('请指定数据目录之外、尚不存在的备份目录')
    target.mkdir(parents=True, mode=0o700)
    try:
        with sqlite3.connect(source / 'system.db') as live, sqlite3.connect(target / 'system.db') as snap:
            live.backup(snap)
        credits_db = source / 'credits_meta.db'
        if credits_db.is_file():
            with sqlite3.connect(credits_db) as clive, sqlite3.connect(target / 'credits_meta.db') as csnap:
                clive.backup(csnap)
        shutil.copy2(source / 'master.key', target / 'master.key')
        os.chmod(target / 'master.key', 0o600)
        shutil.copytree(source / 'assets', target / 'assets')
        (target / 'backup-info.txt').write_text(
            '获客空间数据备份\n时间：' + now()
            + '\n包括主数据库(system.db)、积分元数据库(credits_meta.db)、加密主密钥和上传资产。'
            + '\n注：若启用了独立 Blnk PostgreSQL 账本库（blnk_prod / blnk_test），请同步执行 pg_dump 备份。恢复前停止 Web、worker 与 blnk-server。\n'
        )
    except Exception:
        # Keep partial backups inspectable; never present them as valid.
        (target / 'INCOMPLETE').write_text('备份未完成，不可用于恢复。')
        raise
    return target


def main():
    parser = argparse.ArgumentParser(description='获客空间本机管理工具')
    parser.add_argument('action', choices=['reset-password', 'backup', 'import-legacy', 'chanjing-verify', 'migrate-oss'])
    parser.add_argument('--username')
    parser.add_argument('--destination')
    parser.add_argument('--source')
    parser.add_argument('--apply', action='store_true', help='实际写入；不传时仅预览')
    parser.add_argument('--cleanup-local', action='store_true', help='迁移至 OSS 校验通过后清理本地副本')
    parser.add_argument('--upload-oss', action='store_true', help='执行备份时同步将数据库快照归档上传至 OSS')
    args = parser.parse_args()
    if args.action == 'chanjing-verify':
        if not args.apply:
            parser.error('蝉镜验收会提交实际生成任务，请传 --apply')
        from .integrations.chanjing_verify import verify
        raise SystemExit(verify(args.destination))

    from .main import create_app
    app = create_app()
    if args.action == 'reset-password':
        if not args.username:
            parser.error('需要 --username')
        password = getpass.getpass('新管理员密码（至少10位）：')
        if password != getpass.getpass('再次输入：'):
            parser.error('两次密码不一致')
        reset_password(app, args.username, password)
        print('管理员密码已更新，既有会话已撤销。')
    elif args.action == 'import-legacy':
        from .legacy_import import import_archive
        if not args.source or not args.username:
            parser.error('需要 --source 和 --username（已有管理员）')
        with app.state.Session() as db:
            db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            user = db.scalar(select(User).where(User.username == args.username))
            if not user:
                parser.error('管理员不存在')
            result = import_archive(db, user, args.source, apply=args.apply)
            if args.apply:
                db.commit()
            print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.action == 'migrate-oss':
        with app.state.Session() as db:
            if args.apply:
                db.connection().exec_driver_sql('BEGIN IMMEDIATE')
            res = app.state.storage.migrate_existing_data(
                db,
                apply=args.apply,
                cleanup_local=bool(args.cleanup_local and args.apply),
            )
            if args.apply:
                db.commit()
            print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        target = args.destination or ('backups/' + datetime.now().strftime('%Y%m%d-%H%M%S'))
        print('备份已保存：' + str(backup(app, target)))
        if args.upload_oss:
            oss_res = app.state.storage.backup_database_to_oss()
            print('云端 OSS 数据库快照已上传：' + json.dumps(oss_res, ensure_ascii=False))


if __name__ == '__main__':
    main()
